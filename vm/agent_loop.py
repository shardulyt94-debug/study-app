"""
Agent loop: LLM <-> tools ka chakkar.

Is file mein:
  api_call()      chat/completions call, retry+backoff (429/5xx/network), tokens+seconds+usage log
  shed_images()   bytes limit (5 MB) ke paas aaye toh purani images hatao. TEXT KABHI NAHI KAATTA.
  run_task()      asli loop: API -> tools (ek ek karke) -> image message -> dobara
  context rule    tokens limit ke paas aaye toh model ko progress.md likhne ko bolo, limit paar toh ruko
                  (chupchaap kaatna nahi)
  controller rule (code mein, LLM pe nahi): output ki pdf/docx/pptx ke akhri badlav ke baad inspect_document
                  nahi chala toh final jawab accept nahi hota (jab tak inspect_document tool registered hai)
"""
from __future__ import annotations

import json
import os
import random
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import requests  # pyright: ignore[reportMissingModuleSource]

import config
import events
import tools  # noqa: F401  (import se saare tools registry mein register hote hain)
from tools import registry
from session import Session


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# ---------- settings (.env mein badal sakte ho) ----------
MAX_RETRIES = _env_int("AGENT_MAX_RETRIES", 5)
STREAM = _env_int("AGENT_STREAM", 1) == 1                 # 1 = streaming on, 0 = purana tarika
READ_TIMEOUT = _env_int("AGENT_READ_TIMEOUT", 600)        # ek API call ka max intezaar (seconds)
CONTEXT_LIMIT = _env_int("AGENT_CONTEXT_TOKENS", 120000)  # verify nahi: model ki asli limit. Isse upar jaye toh run ruk jaata hai
WARN_RATIO = 0.85                                          # limit ke itne hisse pe model ko progress.md likhne ko bolo
USE_CACHE = _env_int("AGENT_CACHE", 1) == 1
# AICredits: Claude ke liye "cache": true (verify nahi: kya-kya cache hota hai)
IMAGE_TOKENS = 1600                                        # andaza, har image ke liye
SOFT_BYTES = 1_200_000       # isse upar: purani (dekhi hui) view_image images hatao
HARD_BYTES = 2_000_000       # API limit 5_242_880 hai. Isse upar tabhi user ki original photos hatao
BYTES_LIMIT = SOFT_BYTES     # purana naam (compat)
RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
MAX_INSPECT_REMINDERS = 3
OUTPUT_SUFFIX_MUST_INSPECT = {".pdf", ".docx", ".pptx"}

NOTE_OLD_IMAGE = ("[image bytes limit ki wajah se hata di gayi. Jo isme tha wo scratch ke description file mein "
                  "hona chahiye; wahan na ho toh view_image se dobara dekh]")
NOTE_FIRST_PHOTOS = ("[user ki photo bytes limit ki wajah se hata di gayi. Originals container mein hain "
                     "(upar [photo: path] likha hai). Description scratch mein na ho toh view_image se dekh]")


def _msg_bytes(m: dict) -> int:
    return len(json.dumps(m, ensure_ascii=False).encode("utf-8"))


def payload_bytes(messages: list[dict]) -> int:
    return len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))


# =================================================================== API
class ApiError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(f"HTTP {status}: {text}")
        self.status = status
        self.text = text


@dataclass
class Reply:
    message: dict
    finish_reason: str
    prompt_tokens: int | None
    completion_tokens: int | None
    seconds: float
    usage: dict = field(default_factory=dict)     # poora usage (cost, cache wali fields jo bhi aayein)


def _parse(resp: requests.Response, seconds: float) -> Reply | None:
    try:
        data = resp.json()
        choice = data["choices"][0]
        raw = choice["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    content = raw.get("content")
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    msg: dict = {"role": "assistant", "content": content or ""}
    calls = []
    for tc in raw.get("tool_calls") or []:
        fn = tc.get("function") or {}
        args = fn.get("arguments")
        if not isinstance(args, str):
            args = json.dumps(args or {}, ensure_ascii=False)
        calls.append({"id": tc.get("id") or f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                      "function": {"name": fn.get("name", ""), "arguments": args or "{}"}})
    if calls:
        msg["tool_calls"] = calls
    usage = data.get("usage") or {}
    return Reply(msg, choice.get("finish_reason") or "", usage.get("prompt_tokens"),
                 usage.get("completion_tokens"), seconds, usage if isinstance(usage, dict) else {})


def _retry_after(resp: requests.Response) -> float | None:
    try:
        return float(resp.headers.get("Retry-After", ""))
    except ValueError:
        return None


class StreamCut(Exception):
    """Stream beech mein tuti. partial = ab tak ka bacha hua text-only jawab (ya None)."""
    def __init__(self, reason: str, partial: "Reply | None" = None):
        super().__init__(reason)
        self.reason = reason
        self.partial = partial


def _build_reply(text: str, tool_acc: dict, finish: str, usage: dict, seconds: float) -> Reply:
    msg: dict = {"role": "assistant", "content": text}
    calls = []
    for i in sorted(tool_acc):
        s = tool_acc[i]
        if not s["name"]:
            continue
        calls.append({"id": s["id"] or f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                      "function": {"name": s["name"], "arguments": s["args"] or "{}"}})
    if calls:
        msg["tool_calls"] = calls
    return Reply(msg, finish, usage.get("prompt_tokens"), usage.get("completion_tokens"), seconds, usage)


def _read_stream(resp: requests.Response, t0: float) -> Reply:
    parts: list[str] = []
    tool_acc: dict[int, dict] = {}
    finish, usage, done = "", {}, False

    def cut(reason: str) -> StreamCut:
        text = "".join(parts)
        keep = len(text) >= 300 and not tool_acc      # sirf text bacha sakte hain, adhoora tool call nahi
        partial = _build_reply(text, {}, "length", usage, time.time() - t0) if keep else None
        return StreamCut(reason, partial)

    try:
        for raw in resp.iter_lines():
            if not raw:
                continue
            line = raw.decode("utf-8", errors="replace")
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if chunk.get("error"):
                raise cut("server error: " + str(chunk["error"])[:100])
            if isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                usage = chunk["usage"]
            for ch in chunk.get("choices") or []:
                delta = ch.get("delta") or {}
                c = delta.get("content")
                if isinstance(c, str) and c:
                    parts.append(c)
                for tc in delta.get("tool_calls") or []:
                    slot = tool_acc.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    slot["name"] = slot["name"] or fn.get("name", "")
                    slot["args"] += fn.get("arguments") or ""
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
    except requests.RequestException as e:
        raise cut(type(e).__name__) from e
    if not (done or finish):                       # connection chupchaap band ho gaya
        raise cut("stream bina end ke band hua")
    return _build_reply("".join(parts), tool_acc, finish, usage, time.time() - t0)


def api_call(messages: list[dict], use_tools: bool = True) -> Reply:
    url = f"{config.BASE_URL}/chat/completions"
    payload: dict = {"model": config.MODEL, "messages": messages, "max_tokens": config.MAX_TOKENS}
    if USE_CACHE and config.MODEL.startswith("anthropic/"):
        payload["cache"] = True
    if use_tools:
        payload["tools"] = registry.schemas()
    if STREAM:
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
    headers = {"Authorization": f"Bearer {config.API_KEY}"}
    last = "unknown"

    for attempt in range(MAX_RETRIES + 1):
        t0 = time.time()
        wait: float | None = None
        resp = None
        try:
            resp = requests.post(url, headers=headers, json=payload, stream=STREAM, timeout=(15, READ_TIMEOUT))
            if resp.status_code == 200:
                reply = _read_stream(resp, t0) if STREAM else _parse(resp, time.time() - t0)
                if reply:
                    return reply
                last = "response ka format galat: " + resp.text[:200]
            elif resp.status_code in RETRY_STATUS:
                last = f"HTTP {resp.status_code}: {resp.text[:200]}"
                wait = _retry_after(resp)
            else:
                raise ApiError(resp.status_code, resp.text[:1500])
        except StreamCut as cut:
            if cut.partial is not None:
                events.info(f"  [stream beech mein tuta ({cut.reason}), par {len(cut.partial.message['content'])} chars bach gaye, wahin se aage]")
                return cut.partial
            last = f"network: {cut.reason}"
        except (requests.ConnectionError, requests.Timeout) as e:
            last = f"network: {type(e).__name__}"
        finally:
            if resp is not None:
                resp.close()

        if attempt < MAX_RETRIES:
            delay = min(wait, 90) if wait else min(60, 2 ** (attempt + 1)) + random.random()
            events.info(f"  [API dikkat: {last[:150]} | request {payload_bytes(messages) // 1024} KB] {delay:.0f}s baad dobara ({attempt + 1}/{MAX_RETRIES})")
            events.log_event({"event": "api_retry", "attempt": attempt + 1, "reason": last[:200], "wait": round(delay, 1)})
            time.sleep(delay)
    raise ApiError(0, f"{MAX_RETRIES + 1} koshish ke baad bhi fail: {last}")


# =================================================================== images (bytes)
def _has_image(m: dict) -> bool:
    c = m.get("content")
    return isinstance(c, list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in c)


def estimate_tokens(messages: list[dict]) -> int:
    """Mota andaza (chars/3, image ~1600). Asli count API ke usage se aata hai, ye uska backup hai."""
    total = 0.0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            total += len(c) / 3
        elif isinstance(c, list):
            for p in c:
                if p.get("type") == "image_url":
                    total += IMAGE_TOKENS
                else:
                    total += len(p.get("text", "")) / 3
        for tc in m.get("tool_calls") or []:
            total += len(tc["function"]["arguments"]) / 3
    return int(total)


def _strip_images(m: dict, note: str) -> int:
    """Message ki images ko chhote text note se badlo (caption wale text parts waise hi rehte hain). Returns kitni hatin."""
    n, parts = 0, []
    for p in m["content"]:
        if isinstance(p, dict) and p.get("type") == "image_url":
            parts.append({"type": "text", "text": note})
            n += 1
        else:
            parts.append(p)
    m["content"] = parts
    return n


def shed_images(messages: list[dict], soft: int = SOFT_BYTES, hard: int = HARD_BYTES) -> tuple[int, int, int]:
    """In-place. SIRF images hatata hai, text, tool results, arguments kuch nahi chhoota.
    1) soft se upar: purani view_image images (sabse purani pehle). Sabse nayi image message bachti hai
       (model ne usse abhi dekha nahi hota).
    2) hard se upar: user ki original photos (pehla user message).
    Model ka rule: jo image dekhi, uska description turant scratch file mein likh, isliye hatane se kuch khota nahi.
    Returns (hatayi hui images, bytes pehle, bytes baad)."""
    sizes = [_msg_bytes(m) for m in messages]
    total = before = sum(sizes)
    if total <= soft:
        return 0, before, total
    removed = 0

    def strip(i: int, note: str) -> None:
        nonlocal total, removed
        removed += _strip_images(messages[i], note)
        new = _msg_bytes(messages[i])
        total += new - sizes[i]
        sizes[i] = new

    img_idx = [i for i in range(2, len(messages)) if messages[i].get("role") == "user" and _has_image(messages[i])]
    for i in img_idx[:-1]:
        if total <= soft:
            break
        strip(i, NOTE_OLD_IMAGE)
    if total > hard and len(messages) > 1 and messages[1].get("role") == "user" and _has_image(messages[1]):
        strip(1, NOTE_FIRST_PHOTOS)
    return removed, before, total


def compact(messages: list[dict], limit: int | None = None) -> tuple[int, int]:
    """Purana naam (compat). Ab sirf images hatata hai. Returns (tokens pehle, baad) andaza."""
    before = estimate_tokens(messages)
    shed_images(messages)
    return before, estimate_tokens(messages)


# =================================================================== controller rule: inspect_document
def _output_mtimes() -> dict[Path, float]:
    out = config.WORKSPACE_HOST / "output"
    if not out.exists():
        return {}
    res: dict[Path, float] = {}
    for p in out.rglob("*"):
        if p.is_file() and not p.name.startswith("."):
            try:
                res[p] = p.stat().st_mtime
            except OSError:
                pass
    return res


def _touched(baseline: dict[Path, float]) -> list[Path]:
    """Is run mein nayi ya badli hui output files. Sirf file ke mtime se mtime ka muqabla (host/container clock ka jhol nahi)."""
    return sorted(p for p, m in _output_mtimes().items() if baseline.get(p) != m)


def _uninspected(touched: list[Path], checked: dict[Path, float]) -> list[Path]:
    if "inspect_document" not in registry.REGISTRY:    # tool registered nahi toh rule off
        return []
    out = []
    for f in touched:
        if f.suffix.lower() not in OUTPUT_SUFFIX_MUST_INSPECT:
            continue
        try:
            if checked.get(f, -1.0) < f.stat().st_mtime:
                out.append(f)
        except OSError:
            pass
    return out


# =================================================================== loop
@dataclass
class RunResult:
    status: str                     # done | done_unchecked | step_limit | context_full | interrupted | api_error
    files: list[Path] = field(default_factory=list)


def _first_line(text: str, n: int = 160) -> str:
    return (text.splitlines() or [""])[0][:n]


def run_task(session: Session, max_steps: int | None = None) -> RunResult:
    max_steps = max_steps or config.MAX_STEPS
    last_prompt: int | None = None       # pichli API call ka asli prompt token count
    count_at_call = 0                    # us waqt messages kitne the
    reminders = nudged_length = nudged_empty = 0
    warned = False
    baseline = _output_mtimes()          # is run se pehle output mein kya tha
    checked: dict[Path, float] = {}      # file -> inspect ke waqt uska mtime

    for step in range(1, max_steps + 1):
        # ---- images (bytes limit). Text kabhi nahi kaatta.
        removed, b0, b1 = shed_images(session.messages)
        if removed:
            events.info(f"  [bytes limit: {removed} image(s) hata di, {b0 // 1024} -> {b1 // 1024} KB. Text waise ka waisa]")
            events.log_event({"event": "images_shed", "removed": removed, "bytes_before": b0, "bytes_after": b1})
            session.log_note("images_shed", removed=removed, bytes_before=b0, bytes_after=b1)

        # ---- context (tokens): chupchaap katna nahi, warn phir ruko
        if last_prompt is not None:
            used = max(0, last_prompt + estimate_tokens(session.messages[count_at_call:]) - removed * IMAGE_TOKENS)
        else:
            used = estimate_tokens(session.messages)
        if used > CONTEXT_LIMIT:
            events.info(f"\n[controller] Context ~{used} tokens ho gaya (limit {CONTEXT_LIMIT}). Aage badhne ke liye naya session "
                        "shuru kar aur bol ki scratch/progress.md padh ke wahin se aage badhe.")
            events.log_event({"event": "context_full", "used": used, "limit": CONTEXT_LIMIT})
            return RunResult("context_full", _touched(baseline))
        if used > CONTEXT_LIMIT * WARN_RATIO and not warned:
            warned = True
            events.info(f"  [context ~{used}/{CONTEXT_LIMIT} tokens: model ko progress.md likhne ko bola]")
            session.add({"role": "user", "content": (
                f"[controller] Context lagbhag bhar gaya (~{used} tokens, limit {CONTEXT_LIMIT}). Abhi scratch/progress.md mein likh: "
                "kya ho chuka, kya baaki hai, kaunsi files ban chuki hain, aur jo tay hua ya seekha. "
                "Phir Shardul ko bata ki naye session mein progress.md se aage badhna padega.")})

        # ---- API
        try:
            reply = api_call(session.messages)
        except KeyboardInterrupt:
            events.info("\n[ruk gaya (Ctrl+C)]")
            return RunResult("interrupted")
        except ApiError as e:
            events.info(f"\n[API error {e.status}] {e.text[:800]}")
            if e.status == 400:
                events.info("  (400 aaye toh: image/format/max_tokens ka issue ho sakta hai. messages.jsonl aur ye text dekh.)")
            return RunResult("api_error")
        count_at_call = len(session.messages)
        last_prompt = reply.prompt_tokens

        msg = reply.message
        cut_ids: set[str] = set()
        if reply.finish_reason == "length":      # kata hua tool call: adhoora JSON chalana nahi
            for tc in msg.get("tool_calls") or []:
                try:
                    json.loads(tc["function"]["arguments"])
                except json.JSONDecodeError:
                    tc["function"]["arguments"] = "{}"
                    cut_ids.add(tc["id"])
        session.add(msg)
        events.log_event({"event": "api_call", "step": step, "model": config.MODEL,
                          "prompt_tokens": reply.prompt_tokens, "completion_tokens": reply.completion_tokens,
                          "seconds": round(reply.seconds, 1), "finish_reason": reply.finish_reason,
                          "usage": reply.usage})
        cost = reply.usage.get("cost")
        events.info(f"  (step {step}: in {reply.prompt_tokens}, out {reply.completion_tokens} tokens, "
                    f"{reply.seconds:.1f}s{f', cost {cost}' if cost is not None else ''})")
        if msg["content"].strip():
            events.info(f"\nAI: {msg['content']}")

        calls = msg.get("tool_calls") or []

        # ---- tool call nahi: jawab khatam ya koi dikkat
        if not calls:
            if reply.finish_reason == "length" and nudged_length < 3:
                nudged_length += 1
                session.add({"role": "user", "content": "[controller] Tera jawab max_tokens pe kat gaya. Jahan ruka wahin se aage chal, "
                                                         "aur bada kaam chhote tukdon mein kar (append_file)."})
                continue
            if not msg["content"].strip() and nudged_empty < 2:
                nudged_empty += 1
                session.add({"role": "user", "content": "[controller] Tera jawab khali aaya. Kaam aage badha ya bata ki kya hua."})
                continue
            touched = _touched(baseline)
            missing = _uninspected(touched, checked)
            if missing:
                if reminders < MAX_INSPECT_REMINDERS:
                    reminders += 1
                    names = ", ".join(f.name for f in missing)
                    events.info(f"  [controller rule: inspect_document baaki hai -> {names}]")
                    session.add({"role": "user", "content": (
                        f"[controller] Ye output file(s) ke akhri badlav ke baad inspect_document nahi chala: {names}. "
                        "Pehle inspect_document chala, jo issue aaye theek kar, phir final jawab de. "
                        "(Fix ke baad file badli toh dobara chalana padega.)")})
                    continue
                events.info("\n[controller] inspect_document ke bina file present nahi karunga: " +
                            ", ".join(f.name for f in missing))
                return RunResult("done_unchecked")
            return RunResult("done", touched)

        # ---- tools, ek ek karke
        answered: set[str] = set()
        try:
            for tc in calls:
                name, raw = tc["function"]["name"], tc["function"]["arguments"]
                if tc["id"] in cut_ids:
                    result = ("STATUS: error\nTera output max_tokens pe kat gaya, ye tool call chala nahi. "
                              "Content kam se kam aadha kar aur chhote tukdon mein append_file kar.")
                else:
                    result = registry.run_tool(name, raw)
                session.add({"role": "tool", "tool_call_id": tc["id"], "content": result})
                answered.add(tc["id"])
                if name == "inspect_document" and (result.startswith("STATUS: ok") or result.startswith("STATUS: partial")):
                    session.note_inspect(raw)
                    for f in _touched(baseline):
                        if f.stem in raw:
                            checked[f] = f.stat().st_mtime
                events.info(f"  [{step}] {name} -> {_first_line(result)}")
        except KeyboardInterrupt:
            for tc in calls:                      # API ko har tool_call ka jawab chahiye
                if tc["id"] not in answered:
                    session.add({"role": "tool", "tool_call_id": tc["id"],
                                 "content": "STATUS: error\nUser ne beech mein rok diya (Ctrl+C)."})
            events.info("\n[ruk gaya (Ctrl+C)]")
            return RunResult("interrupted")

        # tool results ke TURANT baad image message (view_image ne queue ki thi)
        try:
            img_msg = registry.drain_image_message()
        except Exception as e:  # noqa: BLE001
            img_msg = None
            events.info(f"  [image message nahi ban paya: {e}]")
        if img_msg:
            session.add(img_msg)

    events.info(f"\n[controller] {max_steps} steps ho gaye, ruk raha hu. Aage badhna ho toh 'continue' likh.")
    return RunResult("step_limit", _touched(baseline))