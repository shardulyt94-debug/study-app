# Playbook: Notes banana

Jab Shardul lecture ke notes maange (audio transcript + uske apne notes/photos), ye follow kar.
Process fixed hai. Style alag section mein hai (neeche "STYLE A"), taaki baad mein style swap ho sake bina process badle.

## 1. Process (isi order mein)

1. **Material dekh:** `list_materials`, phir `transcribe_lecture` agar transcript nahi hai. Transcript adhoora aaya to Shardul ko bata, aage mat badh.
2. **Outline banao** `scratch/` mein: lecture ke saare topics ki list, order mein. Har topic mein kitna diagram/numerical hoga wo bhi note kar.
3. **Section-by-section likho:** transcript ka ek part `read_file` se padh, uska section turant `append_file` se likh. Poora transcript padh ke ek baar mein mat likh, context kat jaata hai aur notes patle ho jaate hain.
4. **PDF banao:** WeasyPrint se (`run_command`).
5. **`inspect_document` chala.** `partial` aaye to issues padh ke fix kar.
6. **Diagram wale pages** `render_pages` + `view_image` se khud dekh: label, condition, overlap, kata hua text.
7. **Fix karke dobara inspect.**
8. **Final reply chhota:** kya bana, kya cover nahi hua, aur "ye check kar le" list.

## 2. Transcript ke rules

- Transcript mein sound-alike galtiyan hoti hain (jaise "organization" = normalization). Sirf tab badal jab material (Shardul ke notes, book, slides) se confirm ho. Warna `[unclear]` likh.
- Gender, naam, numbers, details apne se mat badal.
- Raw transcript alag file mein rakh, notes mein mat mila.
- Source (transcript ya Shardul ke notes) mein kuch galat lage (jaise galat formula) to chupchaap fix mat kar. Notes mein flag kar aur end ki "check kar le" list mein daal.

## 3. Depth rule

- Transcript ka **har topic** cover hona chahiye. Koi topic chhoda to end mein clearly likh ki kya cover nahi hua.
- Lecture lambi ho to half-half bana sakta hai, par har file ke top par coverage likh (kaunsa hissa cover hai, kaunsa nahi).
- Output PDF mein jaayega, chat mein ya `.md` mein nahi.

## 4. Diagrams

- Jis concept ko diagram ke bina samjhana mushkil hai (graph, wave, circuit, process, field lines), uska diagram zaroor.
- Tools: matplotlib (graphs, waves), schemdraw (circuits), Graphviz (flow). Container mein internet hai, zarurat ho to pip install ya repo clone kar sakta hai.
- Bana nahi paaya to web se image try kar. Wo bhi nahi hua to `[DIAGRAM: kya dikhana hai, labels, conditions]` likh aur end ki list mein daal.
- Har diagram labelled ho, aur condition likhi ho (jaise `T < Tc`).
- Bytes limit: ek step mein ~2 MB se zyada image mat dekh. Ek ek page render kar, saare ek saath nahi.

## 5. STYLE A (abhi ka style, ye section baad mein swap hoga)

**Language:** Hinglish mein explanation. Definitions, statements, exam answers simple English mein. Technical terms English mein hi. English simple rakh, Shardul ki English bahut strong nahi hai.

Notes ka maqsad: Shardul ko dobara source (lecture, book) kholna na pade.

1. **Pehle ek line mein "ye topic kya hai".** Har topic ki shuruaat core idea se. Agar 1-2 line mein nahi likh paa raha, to samajh hi adhoora hai.
2. **Samajh pehle, yaad baad mein.**
   - Sirf "kya" nahi, "kyun" bhi. Wahi cheez exam mein naya sawal aane pe kaam aati hai.
   - Har concept ke saath ek chhota example ya picture, par sirf jahan zarurat ho.
3. **Visual jahan visual ka kaam ho.** Graph, circuit, process, flow: inko words mein samjhana mushkil hota hai. Diagram labelled ho, aur ye bhi likha ho ki kis condition mein sach hai.
4. **Kam shabd, par poore.** Bullets chhote, par koi step ya condition gayab na ho. Lambi lines mein bhi sirf wahi jo definition ya proof ke liye zaroori hai.
5. **Formulas aur numericals.**
   - Har formula ke baad symbols ka matlab.
   - Solved example: given, formula, substitute, answer. Bas.
   - Jahan step non-obvious ho, wahan ek line ki wajah.
6. **Alag-alag cheezein alag dikhein.**
   - Source mein jo tha, aur jo tune upar se joda, dono alag label ke saath.
   - Jahan source galat ya unclear tha, wahan chupchaap fix nahi, flag.
7. **Revision ke liye banaye hue.**
   - Saaf headings, logical order.
   - Har topic ke end mein 3-5 line ki summary.
   - Poore chapter ke end mein formulas ki list.
   - Important cheezein kam flag ki hui, sab important nahi hota.
8. **notes kisi bhi cheez ke ho sakte hain (lecture, meeting, interview), pehle pehchan, phir Style A ke principles uske hisaab se lagao, aur reply mein bata ki tune kya maana.**

Is list ke bahar kuch extra format (boxes, numbered equations, tables, fixed flags) apne se mat jod.
