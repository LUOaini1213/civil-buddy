#!/usr/bin/env python3
"""Plants one bug at a time in the English terms reader or its scorer and checks that scripts/test_english_terms.py notices.

    python scripts/mutate_english_terms.py [--jobs 2] [--only TEXT]

Not part of CI (each bug is one run of the test file). A bug that the tests do not notice is printed and the exit code is 1.
The files in the repository are not touched: the planted copy is written to a temporary folder.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
READER = ROOT / "packing_assistant" / "tools" / "english_terms.py"
SCORER = ROOT / "test" / "benchmarks" / "english_terms" / "score.py"

#: (file, what is broken, old text, new text)
BUGS = (
    (READER, "the gate lets words through that stand on no page", "                return False\n        mine =", "                pass\n        mine ="),
    (READER, "the gate lets a value through that is not in the words", "    if any(not any(_fold(part) in text for text, _f, _l in folded) for part in found.parts):\n        return False", "    if False:\n        return False"),
    (READER, "the gate gives the page where the words begin, not where the value stands", "pages += [p for p in range(first, last + 2) if any(part in doc.raw.get(p, \"\") for part in mine)][:1] if mine else []", "pages += [first] if mine else []"),
    (READER, "an empty part passes", "not all(_fold(p) for p in found.parts)", "False"),
    (READER, "the merge skips the gate", "        if not stands(f, doc):\n            continue\n", "        stands(f, doc)\n        f.pages = f.pages or [f.words[0][1]]\n"),
    (READER, "the model's proposal is not checked against the passages", "            if _right_kind(term, value, sentence):", "            if True:"),
    (READER, "found = \"true\" as text is taken as an answer", "answer.get(\"found\") is not True", "not answer.get(\"found\")"),
    (READER, "the model is asked about everything", "missing = [term for term, _n in TERMS if not terms[term][\"values\"]]", "missing = [term for term, _n in TERMS]"),
    (READER, "a model that is not there is not mentioned", "the local model {name} did not answer, so nothing was asked of it", "no model was used"),
    (READER, "the model may sit on another computer", 'OLLAMA = "http://127.0.0.1:11434"', 'OLLAMA = "http://10.0.0.5:11434"'),
    (READER, "a day for questions passes as the closing date", "if (asks and (not hard or hard[-1] < asks[-1])) or", "if"),
    (READER, "a second, different closing time is swallowed", "        key = f.key if f.key is not None else _fold(\" \".join(f.parts))\n", "        key = 0 if len(f.key or ()) == 2 and not isinstance(f.key[0], str) else f.key\n"),
    (READER, "conflicts are not said", "        return f\"{len(found)} different values. The document has to be clarified: this tool does not choose.\"", "        return \"\""),
    (READER, "pages of the same value are lost", "entry[\"pages\"] = sorted(set(entry[\"pages\"]) | set(f.pages))", "pass"),
    (READER, "p.m. is read as a.m.", "(12 if m.group(\"ap\").lower() == \"p\" else 0)", "0"),
    (READER, "American dates are read the wrong way round", "if month > 12 else", "if False else"),
    (READER, "a year counts as ten months", "(\"month\", number * 12)", "(\"month\", number * 10)"),
    (READER, "a cap is shown as a rate", "                    cap = cap or (_phrase(s.text, start, end, 40), s)\n                    continue", "                    pass"),
    (READER, "fixed charges pass as damages for being late", "                else:\n                    continue\n                if re.search(r\"\\b(?:absen", "                else:\n                    span = (start, end)\n                    before = (start, end)\n                if re.search(r\"\\b(?:absen"),
    (READER, "damages for an absent worker pass", "and not re.search(r\"\\b(?:late|delay\\w*|overrun\\w*|complet\\w*)\\b\", s.text, re.I):\n                    continue", "and False:\n                    continue"),
    (READER, "tender deposit and security deposit are mixed up", "if gap > 260 or (rivals and min(rivals) < gap):", "if gap > 260:"),
    (READER, "an extension is shown as the contract period", "                    option = option or _phrase(s.text, start, end, 40) + self._at(s)\n                    continue", "                    pass"),
    (READER, "a deadline inside the contract period passes", "        if inside and not re.search(", "        if False and not re.search("),
    (READER, "a model that falls silent is not mentioned", "                    silent.append(1)", "                    pass"),
    (READER, "a guarantee's validity passes as the tender's", "self._NOT_VALID.search(lead[-80:]) or", ""),
    (READER, "the warranty is not said beside the defects period", "            if warranties:\n", "            if False:\n"),
    (READER, "\"not bound to accept the lowest\" passes as the basis of award", "if re.search(r\"\\b(?:not|no\\s+obligation|nor|neither|without)\\b[^.;]{0,60}$\", s.text[:m.start()], re.I) or", "if"),
    (READER, "shares of payment pass as criteria", "                continue                            # shares", "                pass                                # shares"),
    (READER, "invoices sent in pass as payment", "                    continue\n                if m.group(\"u\").lower() in (\"month\", \"year\")", "                    pass\n                if m.group(\"u\").lower() in (\"month\", \"year\")"),
    (READER, "the law passes as the conditions", "                if not binds:\n                    continue\n", ""),
    (READER, "common words are glued together", "or (a in _COMMON and b in _COMMON and len(a) > 1)", ""),
    (READER, "a Chinese draft gets the English section", "han * 20 <= latin", "True"),
    (READER, "only the first English file of a draft is read", "for name, body in parts if is_english(body)]", "for name, body in parts[:1] if is_english(body)]"),
    (READER, "a Word file without pages claims pages", "    if len(stored) < 2:\n", "    if False:\n"),
    (READER, "Word page breaks are not counted", "            pages.append(\"\")\n            set_by_hand = True", "            set_by_hand = True"),
    (READER, "a table bar in the text breaks the table", ".replace(\"|\", \"/\").strip()\n    return text if", ".strip()\n    return text if"),
    (READER, "a sentence is taken for the cell of a table", "not re.search(r\"\\b(?:shall|must|will|may)\\b\", value.text)", "True"),
    (READER, "a clause number is taken for points", "and _VALUE_LIKE.search(blocks[follow + 1].text))", "and False)"),
    (READER, "a sum said twice is two sums", "        if out and re.fullmatch(r\"\\s*\\(\\s*\", text[out[-1][1]:m.start()]):", "        if False:"),
    (READER, "the closing date passes as the date of completion", "                    if key[1] in closing or re.search(", "                    if False and re.search("),
    (READER, "a sentence broken off at a number stays broken", "    if re.search(rf\"\\b{_MONTH}$\", before, re.I) and re.match(", "    if False and re.match("),
    (READER, "a fault of the rules is told as a broken file", "        raise ValueError(f\"it cannot be opened, or it is not what its name says ({type(exc).__name__})\") from exc", "        return {}"),
    (READER, "a quoted subject line hides the closing date", "lead = re.sub(r\"\\s{3,}\", \" \", _without_subject(s.text)[previous:m.start])", "lead = s.text[previous:m.start]"),
    (READER, "a sentence broken at a quoted subject line stays broken", "    if re.search(r\"\\b(?:subject|title|heading|marked", "    if False and re.search(r\"\\b(?:subject|title|heading|marked"),
    (READER, "a piece of the subject line passes as the address", "for m in self._PLACE.finditer(_without_subject(text)):", "for m in self._PLACE.finditer(text):"),
    (READER, "the address for the briefing passes as the way in", "                if kind == \"mail\" and re.search(r\"\\b(?:briefing", "                if False and re.search(r\"\\b(?:briefing"),
    (READER, "the name of the row is shown as the address", "                if where:\n", "                if False:\n"),
    (READER, "a month glued to its year is not read", "r\")(?![A-Za-z])\\.?\"", "r\")\\b\\.?\""),
    (READER, "0 days is read out of 4 0 days", "        text = _APART.sub(r\"\\1\\2\", text)\n", ""),
    (READER, "a number cut from its bracket stays cut", "    if re.search(rf\"\\b{_NUMWORD}$\", before, re.I) and", "    if False and"),
    (READER, "a part of the period is shown as the period", "                if self._WITHIN.search(lead):", "                if False:"),
    (READER, "an option said elsewhere is lost", "                options.append(option)\n", "                pass\n"),
    (READER, "an extension on request makes a conflict of validity", "                if self._LONGER.search(lead):", "                if False:"),
    (READER, "the stages of the payment are not read", "if by_place and len(shares) < 2 else None", "if False else None"),
    (READER, "the contractor's own duty passes as payment", "(not pays or not anchor or acts[-1]", "(not pays or acts[-1]"),
    (READER, "a monthly something else is noted as payment", "        if not m or not (re.search(", "        if not m or False and not (re.search("),
    (READER, "a list without the price passes as award criteria", "if len(items) >= (2 if priced else 3) and (priced or of_offers)", "if len(items) >= 2"),
    (READER, "the briefing's lines are not read", "            if listed:\n                told = at", "            if False:\n                told = at"),
    (READER, "the words of page 2 are shown for page 11", "                entry[\"places\"].append(place)", "                entry[\"places\"][0][\"pages\"] = sorted({*entry[\"places\"][0][\"pages\"], *f.pages})"),
    (READER, "the value is cut out of the words shown", "    if len(words) <= limit or at + len(value) <= limit - 20:", "    if True:"),
    (READER, "not found does not say where to look", "            terms[term][\"look\"] = _spoken_of(term, doc)", "            terms[term][\"look\"] = []"),
    # the second test: periods, payment by stages, criteria without weights, addresses, second briefings, names of conditions
    (READER, "the years a price is fixed for pass as the period", "            if begins and (self._FIXED_PRICE.search(s.text) or", "            if begins and ("),
    (READER, "a past lease passes as the period", "(self._FIXED_PRICE.search(s.text) or re.search(r\"\\b(?:was|were|has\\s+been|had\\s+been|have\\s+been)\\b\", s.text[:begins.start()], re.I)):", "self._FIXED_PRICE.search(s.text):"),
    (READER, "a repair within days passes as the defects period", "key[1] if key[0] == \"day\" else key[1] * 30) >= 60:", "key[1] if key[0] == \"day\" else key[1] * 30) >= 0:"),
    (READER, "bare numbers that do not make up the whole pass as weights", "if not (sum(figures) == 100 if bare else 95 <= sum(figures) <= 105):", "if not bare and not 95 <= sum(figures) <= 105:"),
    (READER, "weights told with respectively get the wrong names", "        if told:                                        #", "        if False:                                       #"),
    (READER, "sessions in a table are not read", "                if len(found) == 1 and not self._MEET.search(s.label) and", "                if False and"),
    (READER, "a cover sheet's address is not read", "            if told and self._STREET.search(text) and any(", "            if False and any("),
    (READER, "goods to deliver somewhere pass as the way in", "            if told and self._STREET.search(text) and any(self._CLOSE_NAMED.search(x.text) or re.match(r\"\\W*closing\\b\", x.text, re.I) for x in self.sentences[max(0, at - 3):at + 3] if x is not s):", "            if told and self._STREET.search(text):"),
    (READER, "the total of the table passes as a criterion", "                if weight and names and not re.fullmatch(r\"\\W*(?:sub-?|grand\\s+)?total\\b[^|]{0,30}\", names[0], re.I):", "                if weight and names:"),
    (READER, "a form's name is cut within a word", "                if name[-1:].isalnum() and s.text[m.end():m.end() + 1].isalnum():", "                if False:"),
    (READER, "the shorter of 4 to 6 weeks is lost", "start - len(low.group(0)) if (low :=", "start if (low :="),
    (READER, "a table's row of start or award passes as completion", "    _DONE_ROW = _rx(r\"^\\W*(?:", "    _DONE_ROW = _rx(r\"^\\W*award|^\\W*(?:"),
    (READER, "the time to begin is shown as the period", "or cls._TO_BEGIN.search(lead)", ""),
    (READER, "a duty after the end of the contract is shown as its length", "or cls._AFTER_END.search(tail)", ""),
    (READER, "a time counted once the contract is over is shown as its length", "or cls._ONCE_OVER.search(lead)", ""),
    (READER, "a duty to keep secrets or records is shown as the period", "or cls._DUTY.search(lead)", ""),
    (READER, "a delivery time of every order is shown as the period", "or cls._EACH_TIME.search(tail)", ""),
    (READER, "what a driver must have held is shown as the period", "cls._QUALIFIED.search(lead) or", ""),
    (READER, "a time for each flat is shown as the period", "[\\w-]+(?:\\s+[\\w-]+)?\\s+(?:shall|must|will|is|has|takes?)\\b\", lead[-120:], re.I))", "[\\w-]+(?:\\s+[\\w-]+)?\\s+(?:shall|must|will|is|has|takes?)\\b\", \"\", re.I))"),
    (READER, "the model may offer the time to begin as the period", "        if said and DURATION.search(value) and (Finder._other_time(", "        if False and (Finder._other_time("),
    (READER, "the model may offer an address for goods as the way in", "            return False                                # \"Materials", "            pass                                        # \"Materials"),
    (READER, "the model may offer interest on a late payment as damages", " and not Finder._LATE_PAYING.search(words)", ""),
    (READER, "two sessions are called a conflict to clear up", "    if term == \"briefing\":\n        return f\"{len(found)} dates", "    if term == \"briefing\":\n        return \"does not choose\" or f\"{len(found)} dates"),
    (READER, "a quarter is no date", "sorted([(m.start(), m.end(), (\"date\", _date_key(m))) for m in DATE.finditer(s.text)] + seasons(s.text))", "sorted([(m.start(), m.end(), (\"date\", _date_key(m))) for m in DATE.finditer(s.text)])"),
    (READER, "a month inside a full date is read twice", "if not any(a < m.end() and m.start() < b for a, b in days) and not re.search(", "if not re.search("),
    (READER, "a building finished long ago gives the date of completion", "and not re.search(r\"\\b(?:was|were|has\\s+been|had\\s+been)\\s+(?:\\w+\\s+)?(?:complet", "and not re.search(r\"\\b(?:zzz)\\s+(?:\\w+\\s+)?(?:complet"),
    (READER, "1 + 2 years is read as 2 years", "    sums = []\n    for m in SUMMED.finditer(text):", "    sums = []\n    for m in ():"),
    (READER, "a year of option is added to the years", " and not re.match(r\"\\W*(?:option|extension|renew)\", text[m.end():], re.I)", ""),
    (READER, "at least one 2-year contract passes as the period", "return 0 if self._ALREADY.search(lead) or self._NOT_PERIOD", "return 0 if self._NOT_PERIOD"),
    (READER, "the title does not count", "            title = self._title(at, s)\n", "            title = \"\"\n"),
    (READER, "a title cut into lines is not put together", "            text = \" \".join([*lines, text])", "            pass"),
    (READER, "any line with years in brackets is a title", " + (\"\" if value.re is DURATION", " + (\"|[(]\\\\s*\" if value.re is DURATION"),
    (READER, "the second phase after a semicolon is lost", "            if s.before.endswith(\";\") and not s.block.cells and", "            if False and"),
    (READER, "the first day of the contract is lost beside the last", "                    if begun and len(DATE.findall(first.text)) == 1:", "                    if False:"),
    (READER, "a tax said in passing hides the payment", "self._ASIDE.sub(\"\", s.text))", "s.text)"),
    (READER, "a tax the contractor pays passes as payment", "|^\\W*(?:[\\w.()]+\\s+){0,2}?(?:gst|vat|tax(?:es)?|stamp", "|^\\W*(?:[\\w.()]+\\s+){0,2}?(?:zzz|stamp"),
    (READER, "shares that do not make up the whole pass as stages", "            if 2 <= len(pairs) <= 20 and 99 <= total <= 101:", "            if 2 <= len(pairs) <= 20:"),
    (READER, "shares of other things pass as stages", "            if not said or self._OTHER_SHARES.search(\" \".join([said, head, *rows[0].block.above[:1]])):", "            if not said:"),
    (READER, "the fee of a team passes as stages", "                continue                                # \"fees\" alone", "                pass                                    # \"fees\" alone"),
    (READER, "the event is shown beside a number of days", "        if not any(not isinstance(f.key[0], str) for f in out):", "        if True:"),
    (READER, "no payment upon completion passes as payment", "if event and not self._NO_PAY.search(s.text) and", "if event and"),
    (READER, "a number of days inside the shares is a second value", "                if len(shares) >= 2 and shares[0].start() <= m.start() < last:", "                if False:"),
    (READER, "a table of contents passes as criteria", " or (head and _follows(own, marks)) or (marks and self._CRITERIA_OPEN", " or (marks and self._CRITERIA_OPEN"),
    (READER, "clauses under the heading pass as criteria", "                if marks and not (head and _follows(own, marks)) and not clause:", "                if marks and not (head and _follows(own, marks)):"),
    (READER, "numbered clauses pass as criteria", "        if last and last[0][0] == \"dotted\" and any(", "        if False and any("),
    (READER, "the next heading passes as a criterion", "            if last[0][0] == \"dot\" or _follows(own, marks) or gap > 14 or (rest.upper() == rest", "            if False and (rest.upper() == rest"),
    (READER, "a tick before the letter hides the item", "[üØ§o*–-]\\s+)", "[*–-]\\s+)"),
    (READER, "documents to hand in and conditions to take part pass as criteria", "            if not (opened or head) or self._NOT_CHOICE.search(s.text):", "            if not (opened or head):"),
    (READER, "marks for the winner's work pass as criteria", "            if s.block.cells or self._MARKED_WORK.search(s.text) or not (", "            if s.block.cells or not ("),
    (READER, "the points of one part pass as the whole", "(said and any(self._PRICE.search(part) or re.search(r\"\\bfinancial\\b\", part, re.I) for part in said.parts))", "False"),
    (READER, "a list hides the stated basis", "                listed.notes.append(\"basis of award: \" + basis)", "                pass"),
    (READER, "the address on the line of the colon is lost", "        whole = [x for x in [first, *(", "        whole = [x for x in [*("),
    (READER, "lines without an address pass as the way in", "        if not (self._STREET.search(\" \".join(whole)) or", "        if False and not (self._STREET.search(\" \".join(whole)) or"),
    (READER, "the contact person ends the address", "            if not self._CONTACT.search(other.text):\n                lines.append(other)", "            if self._CONTACT.search(other.text):\n                break\n            lines.append(other)"),
    (READER, "the site of the works passes as the way in", "            if re.search(r\"\\bfor\\s+(?!the\\s+attention|submission)|", "            if re.search(r\"zzz|"),
    (READER, "the place of the box in the next line is lost", "                    parts, extra = [value, after.text.strip(\" ,.\")], [after]", "                    pass"),
    (READER, "a second session is not looked for", "self._AGAIN.search(s.text) and not _ASK.search(s.text)", "False"),
    (READER, "the closing date passes as a second session", " and not self._CLOSE_NAMED.search(s.text) else 0", " else 0"),
    (READER, "any table with a date passes as the briefing", "or not self._MEET.search(s.block.above[0]) or _ASK", "or _ASK"),
    (READER, "an agreement that takes the conditions in is not heard", "\\b(?:contract|agreement)\\b[^.;]{0,60}\\b(?:governed", "\\b(?:contract)\\b[^.;]{0,60}\\b(?:governed"),
    (READER, "terms and conditions of anything pass", "                if m and (re.search(rf\"^[^.;]{{0,130}}", "                if m and (True or re.search(rf\"^[^.;]{{0,130}}"),
    (READER, "the owner's name is cut from the title", "name = (owner.group(0) if owner else \"\") + name", "name = name"),
    (READER, "the day the contract runs from passes as the closing date", " or re.search(r\"\\b(?:from|since|effective|starting)\\s+(?:on\\s+)?$\", near, re.I):", ":"),
    (READER, "interest for late payment passes as damages", "self._LATE_PRICE.search(s.text) and not self._LATE_PAYING.search(s.text):", "self._LATE_PRICE.search(s.text):"),
    (READER, "what follows a semicolon loses its heading", "else carried if before.endswith(\";\") else \"\"", "else \"\""),
    (SCORER, "a value for an absent term is forgiven", "else (\"wrong\", \"shown for a term the document does not state\")", "else (\"right\", \"\")"),
    (SCORER, "a missing value is forgiven", "            why.append(\"missing \" +", "            [].append(\"missing \" +"),
    (SCORER, "a wrong page is forgiven", "            why.append(f\"page ", "            [].append(f\"page "),
    (SCORER, "an extra value is forgiven", "        why.append(f\"not in the key", "        [].append(f\"not in the key"),
    (SCORER, "sharing the hour is enough", "        return piece_in(value[\"has\"][0], held[\"value\"])", "        return any(piece_in(p, held[\"value\"]) for p in value[\"has\"])"),
    (SCORER, "5% is found in 0.5%", "(\\d+(?:\\.\\d+)?)\\s*\\)?\\s*(?:%|per\\s?cent\\b)", "(\\d+)\\s*\\)?\\s*(?:%|per\\s?cent\\b)"),
    (SCORER, "a second final run is allowed", "            if wanted & set(done.get(\"sha256\") or []):", "            if False:"),
    (SCORER, "a later run writes over the first record", "            held = {**runs[0], \"later\": [*runs[1:], record]} if runs else record", "            held = record"),
    (SCORER, "only the first record is looked at", "    return [first, *first.get(\"later\", [])]", "    return [first]"),
    (SCORER, "the run is written down only at the end", "    save()                                                      # used up", "    pass                                                        # used up"),
    (SCORER, "the ledger in the git folder is not kept", "    return [here / LEDGER, (common", "    return [here / LEDGER] or [(common"),
    (SCORER, "any commit will do", "    if len(commit) < 7 or not head.startswith(commit.lower()):", "    if False:"),
    (SCORER, "a dirty tree will do", "    if _git(root, \"status\", \"--porcelain\", \"--untracked-files=all\"):", "    if False:"),
    (SCORER, "another file will do", "        if digest != item.get(\"sha256\"):", "        if False:"),
    (SCORER, "the seal list is not looked at", "if seal is not None and digest not in seal_list(seal):", "if False:"),
    (SCORER, "a development file passes as final", "        if digest in known:", "        if False:"),
    (SCORER, "sealed files are scored without --final", "        elif digest not in known:", "        elif False:"),
    (SCORER, "a key with a hole passes", "            if not isinstance(entry, dict) or bool(entry.get(\"absent\")) == bool(entry.get(\"required\")):", "            if entry is None:\n                continue\n            if False:"),
)


def noticed(bug) -> tuple[bool, str]:
    path, what, old, new = bug
    source = path.read_text(encoding="utf-8")
    if source.count(old) != 1:
        return False, f"the text to break stands {source.count(old)} times in {path.name}: this bug is out of date"
    with tempfile.TemporaryDirectory(prefix="planted-") as folder:
        copy = Path(folder) / path.name
        copy.write_text(source.replace(old, new), encoding="utf-8")
        env = {**os.environ, "PYTHONUTF8": "1", ("ENGLISH_TERMS_SOURCE" if path == READER else "ENGLISH_TERMS_SCORER"): str(copy)}
        (Path(folder) / "known_files.json").write_text((SCORER.parent / "known_files.json").read_text(encoding="utf-8"), encoding="utf-8")
        said = Path(folder) / "said.txt"        # a file, not a pipe: a pipe stays open as long as any grandchild lives
        with said.open("w", encoding="utf-8") as out:
            try:
                code = subprocess.run([sys.executable, "-X", "faulthandler", str(ROOT / "scripts" / "test_english_terms.py"), "-f"], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                      stdout=out, stderr=subprocess.STDOUT, timeout=240).returncode
            except subprocess.TimeoutExpired:
                return True, "did not end within 240 s"
        text = said.read_text(encoding="utf-8", errors="replace")
    last = [line for line in text.splitlines() if line.startswith(("FAIL:", "ERROR:"))]
    return code != 0, last[0] if last else text.strip()[-160:]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    bugs = [b for b in BUGS if args.only.lower() in b[1].lower()]
    for path in (READER, SCORER):           # a copy without a bug has to pass, or "noticed" means nothing
        if noticed((path, "", "\nimport re\n", "\nimport re\n\n"))[0]:
            print(f"the tests fail on an unbroken copy of {path.name}")
            return 1
    missed = 0
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        for bug, (caught, why) in zip(bugs, pool.map(noticed, bugs)):
            missed += not caught
            print(f"{'noticed ' if caught else 'NOT NOTICED'}  {bug[1]}  [{why}]", flush=True)
    print(f"{len(bugs) - missed} of {len(bugs)} planted bugs noticed")
    return 1 if missed else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
