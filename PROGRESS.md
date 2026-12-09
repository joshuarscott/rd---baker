# Missing Details Check 开发记录

Chenyang( Lucy) Li · ReliefDesk · December 9, 2026

## 从第 11 条消息开始 / Why I started with message 11

Phase 2 的第 11 条消息很适合用来检查 Details 的结果。发帖人在 Pine Mall 求助，需要 6 剂胰岛素。帖子也提到了时间，但“今天早些时候”说的是冰箱里的药什么时候变质。协调员读完还得问一句，“替换的药最晚什么时候需要送到？”我想让 ReliefDesk 能指出这个缺口，同时保留发帖人已经讲清楚的地点和数量。

Message 11 in our Phase 2 test set asks for six doses of insulin at Pine Mall. It even gives a time, “earlier today,” but that tells us when the medication spoiled. A coordinator reading the post would still need to ask when the replacement is needed. I wanted ReliefDesk to ask about delivery time so the writer would only have to answer the part they had left out.

我从团队的 `main` 提交 `ca0e4fb` 开始。这个版本已经合入了 Yuri 在 PR #9 中完成的多语言报告和浏览器视图。我的改动在本地分支 `lucy/missing-details-check`，沿用 Phase 2 的消息编号、脱敏英文文本和 Details 字段。[团队基础版本](https://github.com/joshuarscott/rd---baker/commit/ca0e4fbe972ee320890f0148954ceb0b5d7d9ef4)

I started from team commit `ca0e4fb`, after Yuri’s multilingual reports and browser view were merged through PR #9. On my local branch, `lucy/missing-details-check`, I reused the message IDs, redacted English text and extracted Details fields already available in Phase 2.

## 协调员怎么用 / What the coordinator sees

输入 `check details` 可以列出可检查的求助，输入 `check details 11` 可以查看指定消息。程序显示脱敏原文，核对求助地点、每种物资的数量，以及需要帮助的时间。在这个例子里，只会追问时间。给原帖加上 “We need it by 6 p.m.” 后再检查，屏幕上会显示这个截止时间，追问随之消失。协调员可以自己决定是否联系发帖人。

Typing `check details` lists eligible requests. Typing `check details 11` opens that message, shows its redacted text and checks where help is needed, how much of each supply is requested, and when it is needed. In the insulin example, only the timing question comes up. Add “We need it by 6 p.m.” and the check displays the deadline with no further question. The coordinator decides whether to contact the writer.

程序先选出当前求助的语句，再通过本机的 `ollama.chat()` 请模型引用物资和时间。Python 回到脱敏原文核对这些引用，把数字和它实际修饰的物资对上，再生成问题。地点沿用 Phase 2 对求助地点的判断。发件人、手机定位和接收时间留在本地日志里。检查以单条消息为单位，涉及几批物资、不同送达安排时，协调员仍应对照屏幕上的原文。

The command selects the clauses about the current request and calls local `ollama.chat()` for quoted items and timing. Python checks the quotes against the redacted text, matches quantities to their items, and writes the follow-up questions. It uses the request location identified in Phase 2. Sender details, phone coordinates and receipt times stay in the local log. Timing is assessed for the selected message as a whole, so the displayed source still matters when a writer gives different delivery instructions for different items.

## 测试改变了哪些做法 / What changed during testing

最初，模型有时会认出 “doses of insulin”，却接着问需要几剂。另一条消息同时需要水和 12 盏灯，模型又漏掉了灯。我把核对步骤改成先查物资前紧挨着的数量，再用 Phase 2 已提取的需求补查漏项。这样可以保留 “6 doses of insulin”，也能在同一条消息里记录灯的数量，同时继续追问水需要多少。测试里也保留了“5 名伤员需要绷带”这个例子，防止程序把 5 当成绷带数量。

In an early run the model found “doses of insulin” and still asked how many doses were needed. In another it missed 12 lanterns when the writer also asked for water. I changed the check to look for a number attached to each item and to use the Phase 2 needs list to recover a counted item the model had skipped. It can now record the lanterns and still ask how much water to send. I also kept a case about bandages for five injured people to catch any future mix-up between the patient count and the supply count.

时间也需要结合上下文判断。我用“救护车下午两点坏了，现需要机械师”检查过去的事件时间，又用西语消息走了一遍完整流程。一次翻译把时间写成了 “before lunch”，程序还在追问。我补上了对这类相对时间的识别，并把当时实际产生的英文句子保留在测试里，避免下次翻译换一种措辞就测不到这个问题。

Timing needed a separate check. I used a request for a mechanic with a breakdown time of 2 p.m., then tried the whole workflow in Spanish. On one run the English translation said “before lunch,” and the checker still asked when the blankets were needed. I added support for deadlines tied to everyday events and kept that exact English sentence in the test set so the case can be repeated even if a later translation uses different wording.

## 最终验证 / What passed

| 验证 / Check | 结果 / Result |
|---|---|
| 自动测试 / Automated suite | 19/19 个测试方法通过，包括团队原有的 10 个、8 个新增离线测试和 1 个真实模型测试方法。 / All 19 test methods passed, including 10 existing tests, 8 new offline checks and 1 live-model test method. |
| 本机模型 / Local Ollama | 真实模型测试方法内的 21/21 个场景通过，逐条比对实际追问和预期追问，并核对指定的已知事实。 / All 21 scenarios inside the live test passed. Each compared the follow-up questions with the expected set and checked the specified known facts. |
| Phase 2 批处理 / Batch regression | 从空目录重新导入 52 条消息，得到 7 个事件。三组分别有 20、15、10 条来源，另有 4 个独立事件。两条无关消息和第 46 条单独审阅消息也按预期处理。 / A fresh 52-message run produced 7 incidents. Three groups had 20, 15 and 10 messages, and four incidents had one message each. Two unrelated posts and restricted message #46 were routed as expected. |
| 同地点的两条求助 / Two requests at one site | 在同一份日志里分别检查 #1 和 #11。#1 追问饮用水数量，#11 保留 6 剂胰岛素。检查前后日志、报告和单独审阅文件逐字节一致。 / Checking #1 and #11 separately kept the water and insulin requests distinct. The saved log, report and review note were byte-identical before and after both checks. |
| 命令行和翻译 / CLI and translation | 两条新录入的英文消息重现了“补上 6 p.m. 后追问消失”的结果。西语录入也通过了检查，并生成西语 TXT 和 HTML。该次报告导出中，一条翻译证据触发了团队原有的英文回退标记。 / Two freshly entered English posts reproduced the 6 p.m. demo. Spanish intake also passed and produced Spanish TXT and HTML drafts. In that export, one evidence line retained its English text with the team’s translation-review marker. |

## 文件和复现 / Files and reproduction

总共改了 5 个文件。两个现有文件接入命令并补充用户说明，三个新文件分别保存功能实现、测试和这份记录。

Five files changed. Two existing files add the command and user instructions. Three new files contain the checker, its tests and this progress record.

- [main.py](main.py) — 选择消息和命令入口 / message selection and CLI entry point
- [llm/missing_details.py](llm/missing_details.py) — 物资、数量、时间核对和追问 / evidence checks and follow-up questions
- [tests/test_missing_details.py](tests/test_missing_details.py) — 离线与真实模型测试 / offline checks and live scenarios
- [README.md](README.md#check-a-request-for-missing-details) — 两条消息的演示步骤 / two-message walkthrough
- `PROGRESS.md` — 本次开发和验证记录 / implementation and verification record

在仓库根目录运行以下命令可复现测试。第二条需要本机 Ollama 正在运行并已安装 `llama3.2`。

Run these commands from the repository root to repeat the checks. The second command requires a running local Ollama instance with `llama3.2` installed.

```sh
python3 -m unittest discover -s tests -v
RELIEFDESK_LIVE_TEST=1 python3 -m unittest discover -s tests -v
```
