# 完整页面索引原型结果

2026-10-18，仅离线、隔离验证，未改变本次两组MDT运行使用的26页固定manifest。

- 校验33个原始PDF的sha256及实际页数，33/33通过。
- 全618页分别登记物理页、文本原物理行、源文件hash、原生文本hash与OCR补充hash；重读索引校验618/618通过。
- 合入33个已有OCR补充页，原生文本与OCR分字段保存，不覆盖原始抽取。质量状态保留“有视觉抽查/未视觉抽查”等区分，不宣称已验证全部表格。
- SQLite FTS5词法索引约11.1 MB。中文二字词与英文token并行支持；9个试探查询（药名、KPS、脑转移、英文短语等）均返回命中。
- 该9次命中只证明索引与查询工作，不证明top-k临床相关性、召回完整性或比旧系统更好。索引以整页为单元，尚无章节/表格恢复、embedding、重排或Agent视觉工具。
- 抽看复杂表格原页能看到多列证据等级与脚注；因此不能以OCR文本存在替代列归属、脚注与数字可靠性验证。

本地产物在`workspace/traces/gpt6_model_comparison_20261018/full_corpus_prototype/`：

| 文件 | 用途 |
|---|---|
| `build_index.py` | 可复现离线构建；使用当前conda中的PyMuPDF，不安装依赖、不联网 |
| `full_pages.sqlite` | 全页面登记与FTS5索引；未接入Agent |
| `coverage_and_queries.json` | 文件/页/hash验证与试探检索定位 |
| `pre_prototype_contract.json` | 构建前冻结的契约hash |

初次原型因conda未安装pypdf而失败，未产生页面记录；保留空数据库作为失败记录，后使用已安装PyMuPDF完成。未为了运行原型修改MDT环境依赖。

结论：当前文件规模和本地硬件可承载完整页面级索引；后续按ALGORITHM_CONTRACT分阶段接入工具、版式解析与临床检索验收。没有“必须预选26页”这一技术限制。
