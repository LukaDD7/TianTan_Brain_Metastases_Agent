# LabelResultV2 与正文接口

本地实现：`scripts/api_tools.py::drug_label_lookup_skill`，result_version=2.0.0。

2026-10-17核对的官方接口：[DailyMed SPL retrieval](https://dailymed.nlm.nih.gov/dailymed/webservices-help/v2/spls_setid_api.cfm)。列表`/services/v2/spls.json?drug_name=...`返回元数据；单个SPL正文`/services/v2/spls/{SETID}.xml`返回XML。不能把详情当JSON sections读取。SPL命名空间`urn:hl7-org:v3`，section/title与section/text保留正文及表格单元。

工具参数：drug_name、expected_route（可iv/po/it或完整英文）、required_sections（允许的章节ID见函数）。优先规范名/别名；候选元数据题名及正文途径需核对。组合产品不自动当单药产品；途径不明不得声称已确认。openFDA回退说明见[官方药品标签API](https://open.fda.gov/apis/drug/label/)，openfda product信息不完整时不作确认身份的阳性结果。

结果状态content_available/partial_content/metadata_only/no_hits/error/blocked_by_policy；success仅表示所有请求正文可用，不表示患者安全或适应证成立。正文不再按1600字符静默裁剪。章节未返回不能推出没有该禁忌。monitoring_labs只是关键词提示，不能替代监测条款和频率。

offline_fixed仅可读manifest内label_snapshots：canonical_name、path、sha256；快照JSON含route、source_version和safety_sections。doctor_collection_only不读外部标签快照。策略阻断不允许HTTP回退。
