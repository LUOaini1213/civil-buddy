# Trial 0.5.0: tender reply and container plan, nothing to install · 试用版 0.5.0

**下载 `civil-buddy-trial-0.5.0-windows.zip`，解压，双击 `start.bat`。** 不用装 Python，不用 Key，不用联网。Windows 10 / 11，64 位。

**Download `civil-buddy-trial-0.5.0-windows.zip`, unzip it, double-click `start.bat`.** No Python, no key and no internet needed. Windows 10 / 11, 64-bit.

![A list of 24 panels gives 2 containers; the list changes to 30 panels, the plan becomes 3 and five sentences turn yellow](https://raw.githubusercontent.com/LUOaini1213/civil-buddy/main/docs/assets/tender-demo.gif)

**这版能做什么**

- 给它招标文件和构件清单，它读物流条款、排柜，写出可以复制进标书的句子（网页和 Word，中英文都有）。除了柜型和柜数，句子都照抄招标原文，旁边写排柜的数字和要谁确认。
- 最上面写明柜数的依据：用了哪几条条款，哪一条让柜数变多。
- 大块平板都按竖放来排，放在架子上，或者按招标要求放在木箱里；招标写了每柜、每架的限重或每架最多几块，排柜时就守住。
- 清单改了，标出回复里要重新核对的句子。换一天再传新清单，也会自动和上一次比。
- 清单里读不准的行、没读的列和表，会写明，或者停下来问。

**What it does**

- Give it a tender and a panel list: it reads the logistics clauses, plans the containers and writes sentences you can copy into your reply (page and Word, English and Chinese). Except for the container type and the count they repeat the tender's own words, with the plan's figure and who has to confirm it.
- On top it says what the count rests on: the clauses it used, and which one makes the count higher.
- Large flat panels are planned standing upright, in frames or, when the tender asks for them, in crates. Limits per container, per stillage and on the number of panels in one are kept while planning.
- When the list changes, it marks the sentences you must check again, also days later.
- Rows it cannot read with certainty, and columns and sheets it did not use, are named or asked about.

**要知道的 · Good to know**

- 招标文件的写法很多，读错还是会有：先看“柜数的依据”和“从清单读到的内容”，再用柜数。要求板块平放的，程序不会排。Tenders are written in many ways and it can still misread one: check "What the count rests on" and "Read from the list" before you use the count. Panels that must lie flat cannot be planned.
- 产物都是草稿，不能当签认件；绑扎、箱架和到货顺序由人来定，架子的尺寸和自重是程序的假设。Every result is a draft. Lashing, frames and delivery order are decided by people; the size and mass of the frames are assumptions of the program.
- 文件只在你的电脑上处理。只用编的，或者允许公开的文件。Your files stay on your computer; use made-up documents or documents you are allowed to share.
- 还没有用在真实的投标项目或出货上。It has not been used in a real bid or for a real shipment yet.
- 旧的 `v0.4.0-workbench` 是另一个程序（文书工作台），不含排柜。The older `v0.4.0-workbench` is a different program (the document workbench) without container planning.

**试过以后，请告诉我：做成了吗？卡在哪一步？下周真有标书，会不会用？** 写在 [Issues](https://github.com/LUOaini1213/civil-buddy/issues)，或者直接告诉我。

**After trying it, please tell me: did it work, where did you get stuck, and would you use it for a real tender next week?** Use [Issues](https://github.com/LUOaini1213/civil-buddy/issues).

The pack is built and started on a clean Windows machine by [`trial-pack.yml`](https://github.com/LUOaini1213/civil-buddy/blob/main/.github/workflows/trial-pack.yml). `VERSION.json` in the pack names the commit and every package; the `.sha256` file is for checking the download.
