Civil Buddy 试用版 / trial version          (English: scroll down / 英文在下半部分)
==================================

【中文】
给它一份招标文件和一份构件清单：它读出包装和运输条款，排好柜，写出回复草稿。清单改了，它标出要重新核对的句子。

怎么开始（不用安装，不用联网）
  1. 把整个压缩包解压到路径短的文件夹，例如 C:\CivilBuddy。整个路径不要超过 130 个字符。
  2. 双击 start.bat，只开一次。Windows 弹出安全提示时，点“更多信息”，再点“仍要运行”。第一次可能要一两分钟。
  3. 网页会自动打开（右上角可以换中英文）。先点“运行自带的例子”。黑色窗口别关，关掉程序就停了。
用自己的文件：在“你自己的文件”里选好两份文件，点“把这两份文件对起来”。samples 文件夹里有练习用的文件：
  先传“中文-招标文件节选”和“中文-构件清单A”，再换成清单 B，看哪几行变黄。只用编的，或者允许使用的文件。
  先对两处，不一样就别用后面的柜数：“柜数的依据”写明用了哪几条条款；“从清单读到的内容”里的件数、总重和那几行
  要和你的表一样。
  换一天再比较也可以：同一份招标文件，传新的清单，它会自动和上一次比。两份文件都换了，
  程序看得出是修订版才比较，看不出来就当作新项目，网页会写明。

清单要有的列（表头上面有标题、下面有合计行都可以）
  编号或名称   编号、板块编号、构件编号、名称、Panel ID、Mark、Description
  数量         数量、件数、Qty、Quantity、Pcs            没有数量列时，每行按 1 件算，网页会写明
  单件重量     单重(kg)、重量（吨）、Unit Wt (kg)、Weight (t)       单位写在表头里；有净重和毛重时用毛重
  尺寸         长、宽、厚，或者宽、高、厚；也可以一列“尺寸(mm)”，写 1500×3600×180
两个可以不填的格
  柜型：招标文件写了几种柜型，或者没写，就在这里选一种。
  每个架放几块板：不知道就空着。大块平板都按竖放来算，放在架子上，或者按招标要求放在木箱里。要求平放的，程序不会排。
限制
  * 清单存成 .xlsx 或 .csv，旧的 .xls 先另存为 .xlsx。一份文件只放一张清单；有几张就合成一张。
  * 一次能排多少行、多少件，网页上写着。多了就按楼层或区域分开传。楼层列不读，所以不按楼层分柜。
  * 招标文件用 .docx、.md 或能选中文字的 PDF；旧的 .doc 先另存为 .docx。扫描件读不了，先做文字识别（OCR）。
状态的意思
  已满足：排柜能证明        部分满足：其余由人确认        不满足：要改
  要由人来定：程序不替人决定，表里写明谁来定              要重新核对：用到的数字变了
看哪个文件：先打开网页上的“物流回复，Word，中文”，前半部分是可以复制的句子：除了柜型和柜数，都照抄招标原文，括号里
  写着要谁确认。其他文件在“技术信息”里。结果都存在 output\web-link 里面，按修改日期排就能找到最新的。都是草稿：
  绑扎、箱架、到货顺序由人来定。文件不会上传到别处。
用完请告诉我：做成了吗？卡在哪一步？下周真有标书，你会用它吗？

【English】
Give it a tender and a panel list: it reads the packing and transport clauses, plans the containers and writes a
draft reply. When the list changes, it marks the sentences to check again.

How to start (nothing to install, no internet needed)
  1. Unzip everything into a folder with a short path, for example C:\CivilBuddy: 130 characters at most.
  2. Double-click start.bat, once. If Windows shows a safety message: "More info", then "Run anyway". The first start can
     take a minute or two.
  3. The page opens by itself. Press "Run the linked demo" first. Keep the black window open; closing it stops the program.
Your own files: under "Your own files" choose the two files and press "Link these two files". To practise, take
  facade_itt_doc.md with facade_panels.xlsx from the samples folder, then facade_panels_rev_b.xlsx, and see which rows
  turn yellow. Use made-up documents, or documents you are allowed to use.
  Check two places first, or do not use the count: "What the count rests on" names the clauses that decide it, and under
  "Read from the list" the pieces, the mass and the rows shown must be those of your own sheet.
  To compare on another day, upload the new list with the same tender: it is compared with your last run. When both files
  are new, they are compared only if they are clearly a revision; the page says so.

Columns the panel list needs (title lines above the header and a TOTAL row below are fine)
  Mark or name          Panel ID, Panel No, Mark, Name, Description
  Quantity              Qty, Quantity, Pcs                   without such a column each row is 1 piece, and the page says so
  Weight of one piece   Unit Wt (kg), Weight (kg), Weight (t)       the unit stands in the header; gross goes before net
  Sizes                 Length, Width and Thickness or Depth; W, H and D; or one column "Size (mm)" with 1500 x 3600 x 180
Two boxes you may leave empty
  Container type: choose one when the tender names several types, or none.
  Panels per stillage: leave it empty if you do not know. Large flat panels are planned standing upright, in stillages or,
  when the tender asks for them, in crates. Panels that must lie flat cannot be planned.
Limits
  * Lists as .xlsx or .csv; save an old .xls as .xlsx. One list in one file; put several sheets together in one.
  * The page says how many rows and pieces fit in one run. Split a longer list by floor or zone. The floor column is not
    read, so containers are not sorted by floor.
  * Tenders as .docx, .md or a PDF with text; save an old .doc as .docx. A scan cannot be read: run OCR first.
Status words
  covered: the plan shows it       partly covered: a person confirms the rest       not met: change something
  needs a person: the program does not decide it, the table says who       check again: its figures changed
Which file to open: "Logistics reply, Word, English" on the page; it starts with sentences you can copy. Except for
  the container type and the count they repeat the tender's own words, and the brackets say who has to confirm them.
  The others are under "Technical details". All results are kept in output\web-link; sort by date to find the newest.
  They are drafts: lashing, crates and delivery order are decided by people. Your files are not sent anywhere.
Please tell me afterwards: did it work, where did you get stuck, and would you use it for a real tender next week?
Problems and ideas: https://github.com/LUOaini1213/civil-buddy/issues
