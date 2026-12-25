# English tender terms

`packing_assistant/tools/english_terms.py` looks up 13 terms in an English tender (PDF with a text layer, or .docx): each value with
the exact words and the page, or "not found".

```bash
civil terms tender.pdf                 # the table; --json for everything, --model off|on|NAME for the local model
civil exec "解析招标 tender.pdf"        # the same table stands first in the draft of an English tender (rules only, no model)
```

What the terms mean and what counts as right was fixed before anything was built: [DEFINITIONS.md](DEFINITIONS.md).

## What was measured

All numbers are counts of terms (files x 13). "Wrong" is a value that should not be there or misses the main point; "missed" is a wrong
"not found".

**First scores.** The rules stood at the commit, then the group was scored for the first time. After that it is development.

| Group | What it is | Rules at | right | partly | wrong | right "not found" | missed | terms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B, 6 files | made up and worded by the author of the rules | 3c89b44 | 65 | 2 | 1 | 9 | 1 | 78 |
| C, 6 files | facts given, worded by local models | a44c0a8 | 56 | 2 | 0 | 11 | 9 | 78 |
| D, 6 files | the same, with general conditions behind | c4f9568 | 56 | 0 | 1 | 13 | 8 | 78 |
| E, 6 files | the same, as letters, schedules, long legal sentences | 91a6ab3 | 46 | 1 | 3 | 11 | 17 | 78 |
| F, 6 files | the same, other owners and trades | 112b769 | 46 | 5 | 1 | 15 | 11 | 78 |

These are the rules alone. Group B says little: one person wrote the tenders and the rules. In C to F the wording is not the author's, and at
first sight 45 of the 261 terms they state were missed and five were wrong. Each time the faults were then fixed by class, and the next group
still found new ones. **A tender in a style the rules have not met will lose some terms again.** C to F are also short, clean and not real.

**After the fixes** groups A to E are at their full score, F misses two terms, and the three real build files have 36 right and 3 right "not
found". That is development, not a result; `floors.json` holds it so that a later change cannot lose it unseen.

The build files are one owner's and one template: Singapore Chinese Cultural Centre, EST/2026/001 to 003, 47, 38 and 55 pages, published at
<https://singaporeccc.org.sg/tenders-quotations/>. Their text and their answer key are not in this repository; `known_files.json` has their
sha256. The general tender reading of this project found 0 of 13 fields in the first real English tender it met
(docs/civil-buddy/real-tender.md). That was another file and another list of fields: the two numbers cannot be put side by side.

**The result** will be the final run on three sealed real tenders: once, at one named commit, by `score.py --final`, in the default setting.
It writes `final_run.json` here. Until that file is here, there is no result on unseen real files.

## The local model

The rules come first. Terms they do not find are put to a small model on this computer (Ollama, 127.0.0.1 only; no other host can be set).
It sees a few passages of the document and names a value; the program shows it only if the words stand on the page, the value stands in the words and
both are of the term's kind. The rule for the default was written down before measuring on D (commit 437fc91): at least three right values for every wrong one,
and at most one wrong value for every three files.

| First scores | rules alone: right / partly / wrong / missed | with gemma3:4b |
| --- | --- | --- |
| C | 56 / 2 / 0 / 9 | 63 / 2 / 0 / 2 |
| D | 56 / 0 / 1 / 8 | 60 / 0 / 1 / 4 |
| E | 46 / 1 / 3 / 17 | 52 / 1 / 4 / 10 |
| F | 46 / 5 / 1 / 11 | 51 / 5 / 2 / 6 |

22 right values more and 2 wrong ones more in 24 files: it is **on by default**. qwen3.5:4b added 4 right and 1 wrong on C and 4 right on D and took longer;
llama3.2:3b added 2 on C. gemma3:4b had worded two files each of C, D, E and F itself.

- **Alone it is not enough.** Asked for all 39 terms of the three build files, with the rules switched off, gemma3:4b said "found" 39 times. The check kept 25: 8
  terms right, 17 partly right, none wrong; 11 were missed.
- **Time on this laptop** (GTX 1650 4 GB, other work running): the rules take 2 to 8 seconds for a file of 38 to 55 pages, nearly all of it reading the
  PDF. The model adds about 5 seconds for each term it is asked about when it can use the graphics card, 10 to 30 seconds on the processor alone. The build files took 7 to
  17 seconds in the default setting.
- **Without it the rules still work** and the result says so ("rules only: the local model gemma3:4b did not answer, so nothing was asked of it").
- The bid posts and their drafts never ask it.

## Files

| | |
| --- | --- |
| `DEFINITIONS.md` | the 13 terms, the answer key, the grades, the rules of the final run |
| `score.py` | scores a key; `--final` scores sealed files once and refuses a second time |
| `known_files.json` | the development files: only these are scored without `--final` |
| `made_up/` | sources, built files and keys of groups A to F; `build.py` builds them (reportlab, python-docx) |
| `floors.json` | what `scripts/test_english_terms.py` holds the reader to |

`python scripts/test_english_terms.py` needs no model and no network and takes about ten seconds; it is the `english-terms` check of
`npm run check`, with no new package and no new job in CI. `python scripts/mutate_english_terms.py` plants 58 bugs in the reader and the scorer, one at a time, and
runs the tests against each; all are noticed. It is not part of CI.

## What it cannot do

- It reads the text layer. A scan has none and is refused, not guessed at.
- It lists what the document says. It does not say which of two values is in force, and it does not read an addendum against the tender.
- "Not found" is this tool's finding, not the document's: look for yourself.
- A value can be true and still not the whole answer: a rate without its cap, one stage of several payments, a delivery date of one part.
- Tables drawn without lines are read by the order of their cells; text set in columns by blanks and rotated pages may come out in the wrong order.
- A .docx has page numbers only where Word stored them; else the number of the paragraph is given.
