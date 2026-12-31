# English tender terms

`packing_assistant/tools/english_terms.py` looks up 13 terms in an English tender (PDF with a text layer, or .docx): each value with
the exact words and the page, or "not found" with the pages where words of that kind stand. A value that stands on several pages is shown with the words of each.

```bash
civil terms tender.pdf                 # the table; --json for everything, --model off|on|NAME for the local model
civil exec "解析招标 tender.pdf"        # the same table stands first in the draft of an English tender (rules only, no model)
```

What the terms mean and what counts as right was fixed before anything was built: [DEFINITIONS.md](DEFINITIONS.md).

## What was measured

All numbers are counts of terms (files x 13). "Wrong" is a value that should not be there or misses the main point; "missed" is a wrong
"not found".

**First scores.** The rules stood at the commit, then the group was scored for the first time. After that it is development.

The five commit ids in the table belong to the working history, which is not published. The state of the final test is published as commit 6628ded; `final_run.json` names it by its working id 4ce603e, and both have the same files.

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

**After the fixes** groups A to E are at their full score, F misses one term, and the three real build files have 36 right and 3 right "not
found". That is development, not a result; `floors.json` holds the made-up groups so that a later change cannot lose them unseen.

The build files are one owner's and one template: Singapore Chinese Cultural Centre, EST/2026/001 to 003, 47, 38 and 55 pages, published at
<https://singaporeccc.org.sg/tenders-quotations/>. Their text and their answer key are not in this repository; `known_files.json` has their
sha256. The general tender reading of this project found 0 of 13 fields in the first real English tender it met
(docs/civil-buddy/real-tender.md). That was another file and another list of fields: the two numbers cannot be put side by side.

## The result: three sealed real tenders, scored once

Run on 2026-12-25 at commit 6628ded by `score.py --final`; the record is [final_run.json](final_run.json). This was the first independent score of this
tool: 27 of 39. The reader was changed afterwards (see below): the numbers here are those of 6628ded, not of the present version. The version after those changes was scored on other files:
41 of 52 with 3 wrong ([the second result](#the-second-result-four-more-sealed-real-tenders-scored-once)), then, after another rework, 86 of 104 with 2 wrong ([the third result](#the-third-result-eight-more-sealed-real-tenders-scored-once)).

- **Three files, chosen by hand**, after a word search for six of the terms (closing date, contract period, security, damages, insurance, award criteria) had hits for at least five
  in each. Not a random sample. The owners are a museum and two charities, not the owner of the build files. They are **not LTA tenders** and not from GeBIZ.
- **The answer key was written by an AI agent** that read the 142 pages. It had not run the reader or read its code; the key was finished after the
  reader was fixed and before the run. Another AI agent built the reader, a third ran the test; agents of one kind
  may share blind spots. After the run, the project owner checked all 39 answers against pictures of the pages and accepted them. Three other AI agents then read the files again without seeing the key: no answer differed, five differed in small points. The scores stay as they were.
- The key writer knew how the scorer compares words, and wrote the pieces of the key so that the scorer can read them.

The scorer ran unchanged; a small script around it kept a copy of the reader's answers outside the repository, and the second table is made from that copy.

| Default setting (rules, then gemma3:4b) | pages | right | partly | wrong | right "not found" | missed | terms | seconds |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| KSL-2025-004, [KidStart Singapore](https://kidstart.sg/wp-content/uploads/2025/07/ITT-for-Office-Lease-Consultancy-Services-23-Jul-2025.pdf) | 34 | 6 | 3 | 0 | 4 | 0 | 13 | 16.1 |
| SHF-2018-001, [Singapore Heart Foundation](https://www.myheart.org.sg/wp-content/uploads/2022/01/Tender-specs-for-SHF-ITT-2018-001-Final.pdf) | 24 | 4 | 4 | 0 | 3 | 2 | 13 | 36.9 |
| SAM-2026-0005, [Singapore Art Museum](https://www.singaporeartmuseum.sg/about) | 84 | 8 | 1 | 0 | 2 | 2 | 13 | 29.9 |
| **All** | 142 | **18** | **8** | **0** | **9** | **4** | 39 | 82.9 |
| Second, for comparison: rules only | 142 | 17 | 8 | 0 | 9 | 5 | 39 | 5.9 |

- **Correct** (right + right "not found"): 27 of 39, 69%, with 0 wrong; exact 95% interval (Clopper-Pearson) 52% to 83%. Rules only: 26 of 39, 67%, 50% to 81%.
- Of the 30 terms the documents state, 18 are fully right (60%, interval 41% to 77%), 8 partly, 4 missed.
- 0 wrong of 39 still allows a true rate of up to 9%. The intervals take the 39 terms as independent. They are not: they come from three files, all from
  Singapore, and two of the files share part of their contract wording (23% of the 12-word runs of SHF stand in one of the other two files). The real uncertainty is larger.
- The files are new to the rules: less than 1% of their 12-word runs stand in the build files.
- The model was asked 14 questions and added one right term (SHF, conditions) and no wrong one, for 77 seconds more. For the missed closing date it offered
  the deadline for questions; the check refused it. The model was already loaded when the run began.

Every term that is not right, looked up in the PDF afterwards. The key was right in all twelve:

| File | Term | Grade | What was lost | Page |
| --- | --- | --- | --- | --- |
| SAM | closing | missed | date and time at the end of a long sentence, behind the subject line for the e-mail | 5 |
| SAM | briefing | missed | place, date and time in a short list, one to a line | 5 |
| SAM | payment | partly | a second clause that counts the days from something else, so the difference between the two was not pointed out | 65 |
| SHF | award criteria | missed | a list of criteria without weights | 10 |
| SHF | defects liability | missed | the warranty period, the only such period in the file | 16 |
| SHF | submission | partly | the address; only the label of its table row is shown as the value | 2 |
| SHF | period | partly | the number of days, in the sentence after the completion date | 8 |
| SHF | payment | partly | the shares of all four stages | 11 |
| SHF | briefing | partly | the place | 3, 10 |
| KSL | briefing | partly | time and place, on the lines below the date | 2 |
| KSL | payment | partly | the general rule (days from the invoice); only the final payment is shown | 21 |
| KSL | submission | partly | nothing; a piece of the subject line for the e-mail is shown as a fourth value | 11 |

What the grades do not show:

- SHF submission is "partly right" by the rules, because the tender box is an optional value of the key. For a person that value is of no use.
- KSL submission: the three addresses are right, but the exact words beside them are the sentence about registering for the briefing, on the same page.
- SHF payment carries a side note about monthly payments that comes from a sentence about something else (page 4).
- Three of the nine right "not found" rest on the definition that a bare word is not a value: insurance and performance guarantee in SHF (page 6), insurance in SAM
  (pages 70, 78, 81). Someone who wants to see such words would count them as missed.

### A second look at the test

After the run another AI agent read the pages behind all 39 answers and the keys. It found no error in the key. It did find that some grades are kinder than a reader would be:

- **Were the words really there?** Yes. All 33 values shown had their exact words on a page that was named, checked again with two other PDF libraries (PDFium, MuPDF).
  But the reader showed one set of words for all pages of a value: of 43 page references, 10 led to a page that says the same in other words.
- **KSL submission**: the words beside the three right addresses were not those about handing in the tender (above). The scorer does not look at the words.
- **SHF and SAM validity** are graded right, but the reader called them "2 different values" that must be clarified. The second value was only how long the owner may ask to extend.
- **SAM period** is graded right, but the value began with a piece of a bracket, and an option to extend was shown as a second period.
- With those three terms as partly right, 24 of 39 are correct. If also the three bare words above count as missed, 21 of 39.

**So:** no term was graded wrong, but about one stated term in seven was missed, once the closing date itself, and about one in four was not complete or had something
beside it that does not belong there. Look at the page before using a value, and look for yourself where it says "not found".

## After the test

The faults were fixed by class, with tests in invented words: a subject line in quotation marks in the middle of a sentence; an address in the row beside its name; date, time and place
of the briefing one to a line; criteria in a list without weights; payment stages one to a clause; a part of the period and an option taken for the period; an extension on
request taken for a second validity; a figure cut from its unit; a date without spaces. Each page now has its own words, notes give their page, and "not found" names the pages to look at.

**The three files are known now, so a later score on them is no longer independent.** The version of the second test gets 30 right and 9 right "not found" of 39 on them, and 36 and 3
of 39 on the build files. That says only that these faults are gone. In every group so far new wordings lost some terms at first sight, and the next tender will probably do the same. A new claim needs new files that
nobody has looked at, better chosen by a rule than by hand, and a key checked by a person. The second test, next, has the new files and the rule; its key still waits for the person.

## The second result: four more sealed real tenders, scored once

Run on 2026-12-25 by `score.py --final` with the reader as it is on the public main (74d138e). The reader was not changed for this
test, neither before nor after it. The scorer got one change before the run: it adds a later record and keeps the first one. The grading is the same. The record is in
[final_run.json](final_run.json) under `later`.

**41 of 52 answers correct (79%), 3 wrong, 4 missed.** The first test had 27 of 39 (69%), 0 wrong, 4 missed.

### How the files were chosen

- **By a rule written down before any candidate was looked up**: complete invitations to tender in English with a text layer, 10 to 150 pages, open on the
  owner's own page without a log-in; the newest file of each owner; one file per owner; owners taken from a fixed list of places, Singapore bodies first; no owner used before.
  One point was settled after the search and before any file was opened: which charities and clubs come first (newest file first).
- **The target was 8 files. It was not reached.** Two were refused by their site and not tried another way (Embassy of Singapore in Bangkok, Centre for Liveable Cities). Three of the
  others had fewer than 10 pages, so by the rule they do not count. The first spare on the list (APEC Secretariat) was taken; the other spares were not downloaded.
- That leaves **four files for the headline**. The three short ones were scored apart and are **never added to it**. This was fixed after the download and before any key was written.
- **AI agents wrote the answer keys**, before the run. **No person has checked them yet.** Other AI agents built the reader and ran this test; agents of one kind may share blind spots.
  Before the run the form, the 13 terms, the checksums and the quoted words of the keys were checked by script. The keys and their open cases are kept outside the repository.
- As in the first test the model was loaded before the run began, and a small script around the unchanged scorer kept a copy of the reader's answers outside the repository.

### The score

| Default setting (rules, then gemma3:4b) | pages | right | partly | wrong | right "not found" | missed | terms | seconds |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| NAFA-MCO-00006, [Nanyang Academy of Fine Arts](https://www.nafa.edu.sg/docs/default-source/corp-docs/contact-us/tenders/nafa-mco-00006.pdf) (marketing agency) | 37 | 8 | 1 | 0 | 4 | 0 | 13 | 13.1 |
| SOTA-2026-007, [School of the Arts](https://www.sota.edu.sg/wp-content/uploads/2026/08/SASOP2026007T.pdf) (repair and painting) | 86 | 5 | 2 | 1 | 3 | 2 | 13 | 55.2 |
| SRCS-ITT-2026-004, [Singapore Red Cross](https://www.redcross.sg/wp-content/uploads/2026/08/Invitation_to_quote_-_Landscaping_for_Red_Cross_Campsite_-_SRCS-ITT-2026-004.pdf) (landscaping) | 20 | 7 | 0 | 0 | 5 | 1 | 13 | 47.9 |
| APEC-RFP-2026, [APEC Secretariat](https://www.apec.org/docs/default-source/projects/tendersrfps/2026/psu_rfp_actwg03-anticorruption-institutions_7-dec-2026.pdf) (research study) | 23 | 2 | 1 | 2 | 7 | 1 | 13 | 58.9 |
| **All** | 166 | **22** | **4** | **3** | **19** | **4** | 52 | 175.1 |
| Second, for comparison: rules only | 166 | 21 | 3 | 3 | 19 | 6 | 52 | 10.6 |

- **Correct** (right + right "not found"): 41 of 52, 79%; exact 95% interval (Clopper-Pearson) 65% to 89%. Rules only: 40 of 52, 77%, 63% to 87%.
- Of the 33 terms the documents state, 22 are fully right (67%, interval 48% to 82%), 4 partly, 3 wrong, 4 missed. The first test had 18 of 30 (60%).
- **It is not shown that the reader has become better.** 79% against 69% is within chance, and the second set has more terms that the documents do not state (19 of 52 against 9 of 39), which
  are easier. New here are **wrong values: 3 of 52** (6%, interval 1% to 16%). The first test had none.
- The files differ a lot: 12 of 13 correct in two of them, 8 and 9 of 13 in the other two.
- The intervals take the terms as independent. They are not: they come from four files.
- The model was asked 25 questions. Two answers were kept: one right (SRCS, period), one partly right (SOTA, submission), none wrong, for 165 seconds more. A little more than half of the model
  ran on the processor, because the graphics card has 4 GB.

**The short set, reported apart:** three files under 10 pages. Most of their terms are not stated at all, so the high count says little.

| Default setting | pages | right | partly | wrong | right "not found" | missed | terms | seconds |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ASEF-2026-CLEANING, [Asia-Europe Foundation](https://asef.org/wp-content/uploads/2026/01/Open-Call-Office-cleaning-services.pdf) | 3 | 6 | 0 | 0 | 7 | 0 | 13 | 14.4 |
| CPAS-2026-PR70, [Cerebral Palsy Alliance Singapore](https://cpas.org.sg/wp-content/uploads/2026/12/3.-PR-Scope-of-Work-for-CPAS-70th-Anniversary_SectionA_InstructionToTenderers.pdf) | 8 | 2 | 1 | 0 | 10 | 0 | 13 | 56.1 |
| SCA-2026-NETTING, [Singapore Cricket Association](https://singaporecricket.org/wp-content/uploads/2026/10/Ball-Stoping-Supply-and-Fabrication-and-Installation-of-22m-Netting-Posts.pdf) | 4 | 2 | 0 | 0 | 9 | 2 | 13 | 42.1 |
| All three | 15 | 10 | 1 | 0 | 26 | 2 | 39 | 112.6 |
| Rules only | 15 | 9 | 1 | 0 | 26 | 3 | 39 | 1.0 |

36 of 39 are correct; of the 13 terms these files state, 10 are fully right. The model was asked 29 questions and one answer was kept (ASEF, conditions, right).

### Every term that is not right

Looked up in the PDF after the run. The key's value stands in the document in all fourteen cases. In three of them (marked *) another reading of the page is possible; see below.

| File | Term | Grade | What went wrong | Page |
| --- | --- | --- | --- | --- |
| SOTA | period | **wrong** | shows 90 days, the time in which the contract begins; completion is given as the end of a quarter, which the reader does not know as a date | 19, 50 |
| APEC | period | **wrong** | shows 3 years, the time for access to the records; the right completion date was read but ranked lower and dropped | 15, 2, 6 |
| APEC | conditions* | **wrong** | shows a set of conditions that the file only names, without the owner's name in front; the main one, in a schedule of the same file, is missing | 9, 11 |
| SOTA | payment | missed | the sentence with the number of days also names a tax, and the reader skips such sentences; the three stages in a table with a column of percentages are not read either | 35, 51 |
| SOTA | award criteria | missed | a list with tick marks before the letters, cut by a small table | 46 |
| SRCS | conditions* | missed | the name stands in a promise to sign an agreement that includes them; the reader looks for "contract" there, not for "agreement" | 12 |
| APEC | payment | missed | four stages in a table with a percentage column, and a clause without a number of days | 5, 6 |
| NAFA | period* | partly | the three years ("three-year retainer") beside the first 12 months | 2, 10, 33 |
| SOTA | submission | partly | the rules found nothing; the model gave the name of the box without the level and the counter | 1, 4, 7 |
| SOTA | briefing | partly | the second session, called "site-show", a word the reader does not know | 2 |
| APEC | award criteria | partly | only the general basis is shown; once it has that, the reader does not look for the list of five criteria | 11, 13 |
| CPAS (short) | submission | partly | the street address; opening hours stand between "address" and the address itself | 2 |
| SCA (short) | submission | missed | the address begins on the line of "to:", the reader expects it on the next line | 3 |
| SCA (short) | award criteria | missed | "Evaluation will be based on ...": a wording the reader does not have | 3 |

**A wrong value also stops the search:** the model is asked only about terms the rules did not find, so it was never asked about the three wrong ones.

### Open cases

The grades stay as the scorer gave them. These are the cases a person should decide:

- **APEC conditions** is "wrong" because the key asks for the owner's name as part of the title. The words shown do stand on page 9 as conditions the contract takes in, and the key has them as an optional value.
  "Partly right" would be fair: 2 wrong and 5 partly instead of 3 and 4; the 41 stay.
- **NAFA period**: if only the first 12 months are the contract period, and the years after them depend on a review, the answer is right (42).
- **SRCS conditions**: the conditions are named but are not in the file. If that is "not stated", "not found" is right (42 or 43).
- **Kind grades** in the main set: SRCS award criteria has the next heading ("PAYMENT") as a fifth criterion; SRCS submission ends with a piece of a bracket; SRCS closing also points to page 9, where the
  same date is the last day to register; NAFA closing is called "2 different values" to be clarified, though they are two stages. With these four as partly right, 37 of 52 are correct.
- **Bare words**: SRCS (page 4) and APEC (pages 12, 19) ask for insurance without naming a kind. "Not found" is right by the definitions. If these two count as missed as well, 35 of 52.
- In the short set, CPAS names evaluation criteria and a closing date that stand in other papers, and SCA asks for a site visit without a date and has a list headed "Terms & Conditions". All four are "not found" by the
  definitions; another reader might want to see them.
- Every value shown had its words on the pages named, checked again with a second PDF library.

### What this test cannot show

- Four files are few, and the sum hangs on each of them. They are **not LTA tenders** and not from GeBIZ. Only one is for building work.
- It says nothing about files that are not open to the public, scans, long civil works contracts or other countries' forms. Files whose site refuses a download are missing.
- The keys wait for a person's check. If one is found wrong, the score stays and the mistake is written here.
- The seven files are used up now: a later score on them is development, and the scorer refuses a second final run on them.

## After the second test

The reader was changed again, by class, with tests in invented words. The score of this version on new files is [the third result](#the-third-result-eight-more-sealed-real-tenders-scored-once). The seven files are in `known_files.json` now.

| Class | The rule now |
| --- | --- |
| A wrong contract period | A length of time is not the period when it is the time to begin, is counted from the end of the contract, belongs to a duty of its own (records, secrets), recurs with every order, or is what a person must have done before. The same guard stands before the local model |
| Completion without a day | Quarters, half-years, months and year ends count as dates; also start and end in two rows, phases in one sentence, the period in the title of the tender |
| Two lengths | "1 + 2 years" is one length; "a two-year contract" is a period; a first period beside the whole one is a value of its own |
| Payment | A table or a list whose rows name a stage and a share is one value when the shares make up the whole; a tax or a deduction said in passing hides nothing; without a number of days, the event the payment waits for |
| Award criteria without weights | A sentence or a heading opens the list, and the marks of its items (letters, 8.1, ticks) say where it goes on and ends; one sentence; one row each. A stated basis is told beside the list |
| Place of submission | An address is known by its street and number, unit or post code, on the lines below, in the sentence or on the cover; a box keeps the words that say where it stands |
| Briefing | A second event is a value of its own; date, time and place under a heading, in rows, or in a table of sessions |
| Conditions | Also when an agreement takes them in or the tenderer accepts them, and under other names ("Standard Contract Conditions"); an owner's acronym belongs to the title |

- **Development scores, not results.** Rules only: all 13 real files at their full score (112 right and 57 right "not found" of 169 terms), groups A to E too, F misses one term. The rules were made while looking at these files.
- **A check for wrong values that does not need the right ones:** each real file was read again without the pages its key names for a term, so that whatever is still shown is wrong or a page the key left out.
  Of 169 terms 4 still showed a value (before the changes 6, among them the two wrong periods): three times the conditions in a list of the tender documents, once a longer warranty for one item.
- **46 whole made-up tenders** as plain text (`made_up/texts/`), 598 terms, two of them general provisions or work rules that state no term at all. They were written to find what the rules lose, and the rules were mended with them.
  The last twelve tenders had 125 of 156 terms right when they were read for the first time, with one wrong value. They have the same author as the rules, so a real tender may well do worse.

## The third result: eight more sealed real tenders, scored once

Run on 2026-12-31 by `score.py --final` at working commit e83b0bb, the version described just above. The record is in [final_run.json](final_run.json) under `later`.

**86 of 104 answers correct (83%), 2 wrong, 6 missed.** 95% interval 74% to 89%. Of the 59 terms the documents state, 42 were found in full (71%, interval 58% to 82%), 10 in part, 1 wrong, 6 missed. The other wrong
value was given for a term that is not stated; the remaining 44 answers are right "not found".

| Default setting (rules, then gemma3:4b) | pages | right | partly | wrong | right "not found" | missed | seconds |
| --- | --- | --- | --- | --- | --- | --- | --- |
| [Singapore Aquatics](https://www.sgaquatics.org.sg/app/uploads/2026/06/20260519-ITT-Queesntown-Published.pdf) (diving equipment, supply and installation) | 25 | 8 | 0 | 0 | 5 | 0 | 57.5 |
| [ICEX, Spain's trade office in Singapore](https://www.icex.es/content/dam/icex/centros/singapur/perfil-contratante/2026/licitacion-contratacion-servicios-construccion-pabellon-espana-siww-2026/briefing-siww-2026.pdf) (building a fair pavilion) | 24 | 4 | 1 | 1 | 5 | 2 | 77.2 |
| [St. Joseph's Institution](https://tenders.sji.edu.sg/tenders), Annex A (landscape services) | 49 | 5 | 2 | 1 | 5 | 0 | 46.6 |
| [Tower Transit Singapore](https://www.towertransit.sg/tenders/tts-itt-2021-0002) (vehicle recovery at two bus depots, 2021) | 49 | 8 | 1 | 0 | 3 | 1 | 56.4 |
| [Singapore Shooting Association](https://singaporeshooting.org/wp-content/uploads/2026/09/SSA-Part-1-Instructions-to-Tenderers_2026-01-1.pdf), Part 1 only (guards) | 14 | 2 | 1 | 0 | 9 | 1 | 63.3 |
| [Singapore Council of Women's Organisations](https://www.scwo.org.sg/pdf/scwo-tender-doc-provision-research-services-15-jul-2026.pdf) (research) | 16 | 3 | 2 | 0 | 6 | 2 | 30.3 |
| [Arts House Limited](https://artshousegroup.sg/images/about/tenders/2026/sifa-2027-festival-village-rfp-packet.pdf) (festival village) | 34 | 6 | 3 | 0 | 4 | 0 | 29.6 |
| [Lifelong Learning Singapore](https://www.lifelonglearningsg.org/tender-notices), conditions of contract only (software) | 28 | 6 | 0 | 0 | 7 | 0 | 59.4 |
| **All** | 239 | **42** | **10** | **2** | **44** | **6** | 420.3 |
| Second, for comparison: rules only | 239 | 38 | 10 | 2 | 44 | 10 | 271.9 |

### Did the rework help?

A little. The reader of the second test was run on the same eight files afterwards, rules only:

| Rules only, same eight files | right | partly | wrong | right "not found" | missed | correct |
| --- | --- | --- | --- | --- | --- | --- |
| before (269c7ac) | 34 | 9 | 1 | 45 | 15 | 79 of 104 |
| after (e83b0bb) | 38 | 10 | 2 | 44 | 10 | 82 of 104 |

Four terms were gained (two contract periods, award criteria, conditions), one was lost to a new wrong value. On the seven files it was mended with, the same rework went from 75 to 91 of 91, rules only. **What a rule learns from one tender
carries over to the next only in part.** The local model adds four more on these files (82 to 86), and none of its four answers was wrong.

### How it was done

- The files were taken in an order written down before any was opened, works first, until eight counted: complete, English, text layer, 10 to 150 pages, one per owner, no owner used before, open on the owner's own page.
  Five were opened and did not count (2, 6, 7 and 8 pages, and one of 230). Two owners have an older works file that was taken instead of the newest; this too was decided before opening. In a set of several files only the longest with instructions or conditions
  was read, so for two owners most terms are rightly "not found". That makes the count of correct answers kinder than the 42 of 59.
- Four AI agents wrote the answer keys without seeing the reader; two others read all files first and then compared. Six points were changed, all before the run. **No person has checked the keys.** The keys, the rule and the open cases are kept outside the repository.
- The number of seconds of the first file under "rules only" was three building plans without any text. They are not walked any more (44 seconds, now 4, same values). That is the only change after the run.

### Every term that is not right

| File | Term | Grade | What was lost |
| --- | --- | --- | --- |
| ICEX | payment | wrong | "following submission of the invoice" without the 30 days |
| SJI | briefing | wrong | a day on which the old contractor leaves, taken for a site visit |
| ICEX | period, damages | missed | "12 hours before the opening"; penalties of 4% and 10% for each hour |
| TTS | damages | missed | 10% for every 15 minutes, in a table |
| SSA | closing | missed | date and time in a table whose columns the text layer mixes |
| SCWO | payment, conditions | missed | "tied to deliverables"; the owner's terms without a title |
| ICEX, SJI | award criteria | partly | the names of the criteria beside their points |
| AHL | payment | partly | the shares of four stages; only the 30 days are shown |
| AHL, SCWO | briefing | partly | that it is held online |
| AHL | period | partly | "or completion, whichever is earlier" |
| SJI | insurance | partly | the contractor's equipment |
| TTS, SCWO | submission | partly | a second value that does not belong there; an e-mail address |
| SSA | conditions | partly | a second name beside the right one |

## The local model

The rules come first. Terms they do not find are put to a small model on this computer (Ollama, 127.0.0.1 only; no other host can be set).
It sees a few passages of the document and names a value; the program shows it only if the words stand on the page, the value stands in the words and
both are of the term's kind. The rule for the default was written down before measuring on D (working commit 437fc91): at least three right values for every wrong one,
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
| `known_files.json` | the development files, now with those of the two final tests: only these are scored without `--final` |
| `made_up/` | sources, built files and keys of groups A to F; `build.py` builds them (reportlab, python-docx). `texts/`: 46 whole tenders as plain text, the key in the first lines |
| `floors.json` | what `scripts/test_english_terms.py` holds the reader to |

`python scripts/test_english_terms.py` needs no model and no network and takes 10 to 20 seconds; it is the `english-terms` check of
`npm run check`, with no new package and no new job in CI. `python scripts/mutate_english_terms.py` plants 144 bugs in the reader and the scorer, one at a time, and
runs the tests against each; all are noticed. It is not part of CI.

## What it cannot do

- It reads the text layer. A scan has none and is refused, not guessed at.
- It lists what the document says. It does not say which of two values is in force, and it does not read an addendum against the tender.
- "Not found" is this tool's finding, not the document's: look for yourself.
- A value can be true and still not the whole answer: a rate without its cap, one stage of several payments, a delivery date of one part.
- Tables drawn without lines are read by the order of their cells; text set in columns by blanks and rotated pages may come out in the wrong order.
- A .docx has page numbers only where Word stored them; else the number of the paragraph is given.
