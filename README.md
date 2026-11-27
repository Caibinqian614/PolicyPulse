# PolicyPulse

金融大模型课程大作业，面向 A 股的政策事件研究应用。当前工作版本为 `0.2.0.dev10`。可导入政策材料、复核行业假设、计算市场反应并导出 Word，也可从「当前案例」打开 V0 体验示例。网页「案例与资料」读取 M1 已验收的官方资料和日线快照。M2 可从命令行离线重算市场模型、异常收益（AR）和累计异常收益（CAR）。V0 的里程碑与确认状态见[开发计划](task_plan.md)。

## 本地运行

在 `金融大模型/PolicyPulse/` 下执行。技术基线为 Python 3.11，本机使用 Python 3.13.13 实测。若本机仅装了 3.13，创建环境时将 `py -3.11` 改为 `py -3.13`。已有该项目环境时直接安装依赖即可。

~~~powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m scripts.m1_data verify
.\.venv\Scripts\python.exe -m scripts.m2_event_study
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
~~~

默认计算银行 `801780` 和非银金融 `801790`。可追加 `--industry 801780` 单算银行，重复提供 `--industry` 可指定两条序列。当前工作区已带 M1 快照，校验和运算均可离线执行。迁移时如缺少快照，运行 `.\.venv\Scripts\python.exe -m scripts.m1_data prepare` 联网重建。此操作通过检查后才更新活动快照。

运行 `.\.venv\Scripts\python.exe -m streamlit run app.py` 后访问 `http://127.0.0.1:8501`，可继续查看 M1 的原文和时间依据。

安装依赖和启动网页时使用同一个 Python 环境。网页提示「PDF 解析依赖未安装」时，用启动网页的解释器执行 `-m pip install -r requirements.txt`，再用 `-c "import pymupdf; print(pymupdf.__version__)"` 核对。若使用本机已有的 `.venv-m6`，上述命令中的 `.venv` 均替换为 `.venv-m6`。

## M6 新建案例与导入政策材料

1. 按「本地运行」安装依赖并启动网页。点击「新建分析」，粘贴 HTTPS 政府官网政策链接（`.gov.cn`），或上传 PDF / DOCX 文件。网页正文链接和官方 PDF 直链均可导入。
2. 点击「提取正文」。按段号核对原文，PDF 会一并显示页码。标有 OCR 的页面来自本机文字识别，请结合原文件检查日期、数字和引文。可修改案例标题，核对或补填公开日期、北京时间和依据。只有日期时，公开时间留空即可。若没有可信的日期线索，日期和时间都可以留空。
3. 点击「保存案例」。案例可通过「当前案例」切换。保存后的地址含案例 ID，刷新或重新打开该地址可恢复案例。相同正文重复导入时会打开已有案例。
4. 「体验示例」打开 2024 年 9 月 24 日的 V0 工作区。新导入案例在「政策识别与复核」查看对应分析。

每份材料上限 10 MiB，PDF 最多 150 页。应用优先读取 PDF 可提取的文字。对于扫描页和文字被转为图形的页面，使用 Windows 已安装的简体中文 OCR 组件逐页识别。若页面含可见内容但无法识别出文字，核对界面会列出页码。遇到无法读取的官网链接，可从官网取得 PDF 或 DOCX 后上传。原文件、正文、来源、发布时间线索与用户登记的信息保存在 `data/processed/v02_m6/cases.db`，属本地数据。导入阶段无需模型密钥。

## M7 新案例的政策识别与行业复核

1. 在「当前案例」选中已保存的政策，打开「政策识别与复核」。首次点击「运行政策识别」会把本案正文发送给已配置的模型。模型供应商、基址、模型名、密钥沿用下文配置。同版本的成功阶段可复用。
2. 模型先提取目标、工具、作用对象及条件，再从首批 8 个申万 2021 一级行业中提出传导假设。政策事实和行业候选都显示原文引句及段号。PDF 引文同时显示页码。
3. 在「待查看的行业假设」选择候选，核对机制、方向和原文依据，填写复核人及理由。可以确认、修改后确认或驳回。选择「修改后确认」时，展开「编辑行业假设」更新机制、方向或引文。刷新后可重新打开结果和复核历史，切换案例时读取对应材料及版本。
4. 新案例的分析和复核保存在 `data/processed/v02_m7/policy.db`。将它和 M6 的 `cases.db` 一同保存即可离线复阅。V0 体验示例使用自己的档案。复核后可在「市场反应」选择获确认的行业。

首批行业为银行、非银金融、房地产、电子、电力设备、汽车、机械设备和家用电器。较长正文按约 1.2 万字符分段识别，引文沿用原段号，完成后按规范化文字归并。 [申万行业分类](https://www.swsresearch.com/institute_sw/allIndex/downloadCenter/industryType)

## M8 新案例的事件日与市场反应

1. 选中已导入案例，在「政策识别与复核」确认待研究的行业，再打开「市场反应」。
2. 展开「核对公开时间」，登记北京时间的公开日期、精度与依据。使用已核实的首次公开信息，可在此更正转载材料页面的日期。已知交易日 15:00 前公开取当日，15:00 及以后或休市日公开取后续首个交易日。交易日只有日期时，系统给出当日和下一交易日，两份结果均标为描述性观察。
3. 选择参考日（如适用）、事件窗口 `[-1,+1]` 或 `[-5,+5]` 和已确认行业，点击「运行市场分析」。页面显示行情覆盖、累计实际收益、逐日 AR、累计 CAR 和回归参数。日线缺失按交易日标记，窗口不齐时 CAR 留空。
4. 历史收盘点位来自申万宏源研究和中证指数。已经归档的行情可离线复算，勾选「重新获取行情」后可请求更新。当前日历覆盖 2024–2026 年，估计期及事件窗均需落在已核对范围内。 [上交所年度休市安排](https://www.sse.com.cn/disclosure/dealinstruc/closed/list/)

「指数层指标」按事件日前、事件日及次日、后续显示分段 CAR。短窗口覆盖 `[-1,-1]` 和 `[0,+1]`，宽窗口覆盖 `[-5,-1]`、`[0,+1]` 和 `[+2,+5]`。同长度历史分位使用估计窗口内连续的等长历史日 AR，计算历史 CAR 不高于本次窗口 CAR 的比例。成交额和振幅倍率分别以 `[-65,-6]` 的有效日中位数为参照，展开「指标口径与基准对照」可查看两条指数的样本天数。缺少必要行情时相关数值留空。 [申万日线字段映射](https://raw.githubusercontent.com/akfamily/akshare/main/akshare/index/index_research_sw.py)

### 个股层指标

在导入案例完成市场分析后，选择一个行业，在三张图下方的「个股层指标」点击「获取个股数据」。首次获取需要访问申万历史分类与腾讯证券公开日线。系统按事件日选择最近生效的申万 2021 版行业归属，同一批股票贯穿整个窗口。历史分类表保留历史证券记录，停牌、退市和行情缺口均可能影响日线覆盖。 [申万历史分类](https://www.swsresearch.com/swindex/pdf/SwClass2021/StockClassifyUse_stock.xls)

- 日收益为当日后复权收盘价除以前一交易日后复权收盘价减 1。窗口收益用窗口末日收盘除以窗口首日前一交易日收盘减 1。只有窗口及其前一个交易日的日线都齐全的股票进入窗口汇总。
- 窗口上涨占比和跑赢比例均以窗口有效股票数为分母。窗口横截面显示个股收益中位数、等权平均值和四分位差（75 分位数减去 25 分位数）。跑赢比例按个股窗口收益严格高于沪深 300 或所选行业指数的窗口实际收益计算。
- 每个交易日按相邻两日都有收盘价的样本统计涨跌。展开「个股窗口涨跌排名与每日收益」可查询单只股票。个股快照保存在 `data/processed/v02_m8/stocks/`，与原运行、行业及窗口交易日绑定，可从「市场反应」或「研究报告」离线重新打开。

`data/processed/v02_m8/market_events.db` 保存事件日复核历史，同目录 `snapshots/` 保存行情和来源。`data/exports/v02_m8/runs/` 保存每次运行的清单及逐日 CSV。归档按案例、材料、政策复核、事件日、窗口和行情快照关联。更正事件日依据或行业复核后，页面按当前版本恢复结果。

## M9 案例列表与研究报告

1. 使用顶部「案例列表」按标题或案例 ID 搜索并打开已保存案例。在「政策识别与复核」确认候选后，按 M8 说明完成「市场反应」。
2. 打开「研究报告」，选择「当前市场反应运行」或一个已归档运行。归档选项显示日期、窗口、分析用途、完整性和运行 ID。历史报告沿用该次运行的政策原文、模型分析、人工复核、事件日记录和行情快照。
3. 运行含多个行业时，在「报告行业」选择本次需要研究的行业。首页展示核心判断、主窗 CAR、首日 AR 及个股广度。主窗口从事件日或所选参考日起至窗口末日。正文依次查看经营条件、行业传导、市场反应和验证条件。逐日结果、计算口径、附图和归档证据在附录。描述性结果列明候选参考日及可用的同口径对照。
4. 点击「下载研究报告（DOCX）」导出当前行业。网页与 Word 共用同一份归档结果。导入案例在 `data/exports/v02_m9/reports/` 下保存 Word 与清单。Word 附录的导出编号可定位清单，并查到本次报告的行业、复核、个股快照、模板版本和 SHA-256 校验值。

选中历史运行后，可保存含 `case` 和 `run` 的本机地址。重新打开地址并进入「研究报告」即可恢复。离线回查和导出需保留 M6 案例库、M7 分析库、M8 事件记录与行情快照，以及 M8 运行目录。

## M10 两案例回归与模型试评

用无密钥的归档工作区执行以下命令。将 `--archive-root` 指向包含 `data/processed/` 的工作区，输出路径需为尚未创建的 JSON 文件。

~~~powershell
python -m scripts.m10_evaluate --archive-root "<归档工作区>" --output "<新建的 JSON 输出路径>"
python -m unittest discover -s tests -v
~~~

默认清单包括 2024 年 9 月 24 日金融政策发布会和 2025 年消费品以旧换新通知。脚本重读原段落与模型草稿，核对材料版本，输出类别命中、工具和对象覆盖、行业 micro Precision / Recall / F1、引文原文存在率以及模型阶段的 Token 和耗时。自由分析 A 组及人工评分可按文件补录。分组、计数口径和输入格式见[评价说明](evaluation/README.md)。

本地回归记录与试评报告保存在 `data/exports/v02_m10/`，执行记录见[开发进度](progress.md#m10-实际验收)。

## M5 研究报告与无密钥复现

1. 保留项目代码、M1 活动快照目录 `data/processed/v0_m1/` 和保存真实模型分析的 `data/processed/v0_m3/policy.db`。迁移时可在应用关闭后复制这些本地数据，再按「本地运行」安装依赖、校验快照并启动网页。复用已有分析、复算行情和导出 Word 可在没有 `.env` 或 LLM 环境变量的情况下完成。
2. 在「政策识别与复核」打开已保存的真实分析，按原文复核待确认的假设。在「市场反应」选中获确认的行业，运行分析。重算会生成对应的归档结果。若需要恢复已有运行，迁移时一并复制 `data/exports/v0_m2/`。
3. 打开「研究报告」，选择行业后核对事件窗口、复核依据和行业结果，点击「下载研究报告（DOCX）」。演示案例的 Word 与导出清单保存在 `data/exports/v0_m5/reports/`。更新复核后需重新运行该行业的市场分析。

本地验收产物位于 `data/exports/v0_m5/`。Word 样例页眉标有「隔离验收样例」，说明其中的复核用于测试。实际案例的待复核候选可在网页查看。验收项目与数值见[开发进度](progress.md#m5-研究报告与复现验收)。

## M4 网页工作区

按「本地运行」使用已安装项目依赖的 Python 环境启动网页，然后打开 `http://127.0.0.1:8501`。

1. 在「案例与资料」核对发布日期、发布会时标、官方正文和三条行情序列。
2. 在「政策识别与复核」查看当前快照的真实分析，或点击「运行政策识别」。已有匹配的模型结果可离线复用。在行业假设下展开段落证据，填写复核人和理由，选择确认、修改后确认或驳回。编辑可调整机制、方向、行业代码或引文，引文需通过原文校验。
3. 在「市场反应」勾选已确认的行业并点击「运行市场分析」。选中两个行业时，同一次运行计算两条序列。用「查看行业」切换相应的累计实际收益、AR 和 CAR 图表，并查看逐日数据和回归参数。

运行结果沿用 `data/exports/v0_m2/<run_id>/`，在清单中绑定活动快照、已选行业、政策分析 ID 和复核记录 ID。重新打开应用会恢复与当前复核及行业选择匹配的已保存运行。修改决定或驳回后，页面只读取新复核版本对应的结果。

M4 使用 M1 真实快照和 M3 真实模型输出在隔离数据库中完成网页联调。实际案例的复核由操作者在网页提交。结果及回归记录见[开发进度](progress.md#m4-网页联调验收)。

## M3 政策识别与复核

V0 M3 从 M1 的 `policy_segments.csv` 读取经校验的官方原文，通过兼容 Chat Completions 的接口分两步调用。第一步提取政策目标、工具、对象、条件和不确定性。第二步根据同一原文和提取结果生成银行 `801780`、非银金融 `801790` 的行业影响候选。候选需要逐段引文、直接或间接关系、传导机制、方向和不确定性。

### 离线演练

~~~powershell
python -m scripts.m3_policy demo
python -m scripts.m3_policy show --analysis-id "<demo 返回的 analysis_id>"
python -m unittest discover -s tests -v
~~~

`demo` 使用人工编写的测试响应验证处理链路。证据校验、候选处理、复核和历史持久化都读取实际 M1 案例并执行生产代码。演练记录标记为 `fixture`，`handoff` 会拦截该来源。当前附有演练验收输出 `data/exports/v0_m3/local_acceptance.json`。

### 配置真实模型

从 `.env.example` 复制项目根目录的 `.env`，填写 `LLM_PROVIDER`、`LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY`。基址可填写兼容接口的根地址或完整 `/chat/completions` 路径。选用的模型须支持 JSON 对象响应。密钥由 `.env` 或环境变量读取，`.env` 已由 Git 忽略。本机已配置 DeepSeek V4.1 Flash，官方接口基址为 `https://api.deepseek.com`，模型标识为 `deepseek-flash`。 [DeepSeek API 接入文档](https://api-docs.deepseek.com/zh-cn/)、[JSON 输出](https://api-docs.deepseek.com/zh-cn/guides/json_mode/)。

~~~powershell
python -m scripts.m3_policy analyze
python -m scripts.m3_policy show
~~~

本次真实验收分析 ID 为 `v0m3-a0362ce59e188f57`。复核前可用 `show --analysis-id v0m3-a0362ce59e188f57`查看原文证据和候选。

重复执行 `analyze` 会复用同输入、模型配置、提示词、Schema 和行业字典的成功阶段。通过 `--refresh` 可明确发起新请求。格式校验失败、限流或可恢复连接故障每阶段最多补救一次，授权失败直接返回。成功阶段、失败尝试、延迟、响应模型、Token 等元数据保存在 `data/processed/v0_m3/policy.db`。只有模型侧实际返回的 Token 用量才会入库。

### 证据与复核

每条引文按文档 ID 与段号校验，折叠空白后比对对应原文。行业候选默认 `pending`。审核人结合原文判断引文是否支持政策解释及行业传导的完整链条，确认后才能形成真实行业交接。

~~~powershell
python -m scripts.m3_policy review --analysis-id "<分析 ID>" --hypothesis-id H001 --decision approved --reviewer "审核人" --reason "原文支持机制"
python -m scripts.m3_policy review --analysis-id "<分析 ID>" --hypothesis-id H002 --decision rejected --reviewer "审核人" --reason "机制证据不足"
python -m scripts.m3_policy handoff --analysis-id "<真实分析 ID>"
~~~

`--decision edited` 需另加 `--edit-file "<UTF-8 JSON 文件>"`。修改文件须含与 `show` 输出的 `candidate` 相同的完整字段。修改经过与原候选相同的证据和 Schema 检查，所有复核存储前后值、审核人、理由和时间。`handoff` 返回同一案例和快照下的去重行业代码及复核 ID，适用于 `approved` 和 `edited` 的真实模型候选。

CLI 入口是 `scripts/m3_policy.py`，服务函数位于 `src/services/policy_analysis.py`，证据与 Schema 校验位于 `src/policy/schemas.py`。

## M2 计算口径

- 从 M1 快照读取已核验的公开时点和交易日历，按北京时间 15:00 划分收盘后公告，并核对计算出的事件日与 M1 一致。
- 用当前交易日收盘点位除以前一个交易日收盘点位再减 1，获得日收益率。缺价影响该日及下一交易日的日收益率。
- 对每个行业在 `[-120,-21]` 的行业与沪深 300 配对收益上拟合含截距 OLS。有效配对少于 80，或常数列与市场收益列秩不足时，记录原因。
- 在 `[-1,+1]` 用行业实际收益减去模型预期收益得到 AR。窗口内 CAR 为逐日 AR 之和。若中途缺少 AR，后续 AR 仍可按日显示，CAR 从缺失处保留为空。
- `simple_excess_return` 是行业与基准日收益的简单差，`cumulative_actual_return` 是行业实际收益按日复利，两者和 CAR 单列。CSV 的收益率字段使用小数，例如 `0.01` 表示 `1%`。CAR 方向标签采用默认阈值 `±0.001`，供后续描述性展示使用。

### M2 输出

每次运行在 `data/exports/v0_m2/<run_id>/` 保存结果。相同快照与计算配置可复用同一运行。不同的行业选择、数据或计算版本具有独立结果目录。

| 文件 | 内容 |
| --- | --- |
| `summary.json` | 事件与行情版本、窗口和参数、行业状态、样本量、`alpha`、`beta`、`r_squared`、窗口 CAR 与逐日数据校验值 |
| `daily_results.csv` | 三个相对交易日的收盘点位、实际收益、基准收益、简单超额收益、预期收益、AR、CAR、行业及基准累计实际收益 |

`complete` 表示请求中的行业均完成，`partial` 表示部分行业完成，`blocked` 表示没有完整结果。若某行业失败，其状态为 `insufficient_observations`、`rank_deficient`、`nonfinite_fit` 或 `incomplete_window`。CLI 完整运行返回退出码 `0`，已保存部分或阻断结果返回 `2`，输入或读取失败返回 `1`。本机真实验收见[开发进度](progress.md)。

## M1 数据与代码入口

活动快照入口为 `data/processed/v0_m1/latest.json`。同级目录以 `snapshot_id` 保存完整版本。`manifest.json` 是事件与数据来源清单，`policy_segments.csv` 保留段落编号，`trade_calendar.csv` 保留 `trade_date` 和 `relative_day`，`market_daily.csv` 保留代码、分类、日期和收盘点位，源响应归档在 `raw/`。指数代码以字符串读取，保留沪深 300 的前导零。

- `src/data/market_snapshot.py` 复用 M1 的快照完整性验证，并加载价格和日历。
- `src/market/event_study.py` 实现事件日、日收益率、OLS、AR 和 CAR。
- `src/services/event_study_run.py` 运行量化流程并发布带版本的结果，`scripts/m2_event_study.py` 是命令行入口。

Git 默认忽略本地快照和输出，可通过上述命令重建。原始技术资料在上级目录。[设计核对](findings.md)记录实施口径与来源选择。
