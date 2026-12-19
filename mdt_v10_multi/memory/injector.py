from __future__ import annotations

import re
from unicodedata import normalize

CHECKLIST = 'AUDIT_MEMORY_CHECKLIST'
AUDIT_METADATA = 'triggered_audit_memory'
CASE_RAG = 'DEV_CASE_RAG_REFERENCE'
CHECKLIST_NOTICE = (
    '以下为历史审计高频漏检核查清单，仅用于提醒核对本例病历 P 与检索权威证据 E。'
    '严禁将 MEM-* 作为 P 或 E 引用；若本例 P 不支持该场景，必须忽略该提醒，严禁强行套用。'
)
RAG_NOTICE = '下列片段来自其他 DEV 病例，只供对照。仅按本例 P 和 E 形成判断及引用。'
AUDIT_INSTRUCTION = (
    'triggered_audit_memory 记录此前各角色实际收到的历史核查提示。回查本例 P 与 E。'
    '识别有效稿件中受某条提醒影响、却缺少本例支持或违反证据适用性的判断；为该判断写审核 Finding，'
    '并在 memory_overtriggered_ids 写入对应的提示 ID。适用性不明确而明确暂缓的判断不计。'
    '只在 memory_overtriggered_ids 列出本次元信息中的 ID，每条最多一次。Finding 正文和引用按本例 P/E 描述。'
)

# Each inner group is an alternative spelling. Multiple groups require co-occurrence
# and raise a check for the reviewer, without classifying the clinical status.
TAG_TERMS = {
    'anti_angiogenic_exposure': (('贝伐珠单抗', '安罗替尼', '阿帕替尼', '雷莫西尤单抗', '抗血管生成',
                                'bevacizumab', 'anlotinib', 'apatinib', 'ramucirumab', 'anti-angiogenic'),),
    'prior_cns_radiation': (('颅内', '脑转移', '脑部', '全脑', 'intracranial', 'brain'),
                            ('既往放疗', '放疗后', '放疗史', '已行放疗', '既往照射', '照射后',
                             '既往srs', 'srs后', 'prior radiation', 'previously irradiated', 'after srs')),
    'planned_neurosurgery': (('开颅', '脑病灶切除', '颅内病灶切除', 'craniotomy', 'neurosurgery'),
                             ('拟', '计划', '待评估', '术前', 'planned', 'preoperative', 'consider')),
    'leptomeningeal_suspected': (('脑膜转移', '软脑膜', 'leptomeningeal'),),
    'intra_extracranial_discordance': (('颅内', 'intracranial'), ('颅外', 'extracranial'),
                                      ('进展', 'progression'), ('稳定', '缓解', 'stable', 'response')),
    'single_arm_evidence_context': (('单臂', 'single-arm', 'single arm'),),
    'cerebral_edema_mass_effect': (('脑水肿', '瘤周水肿', '中线移位', '占位效应', '脑疝', '颅内压增高', '高颅压',
                                    '甘露醇', '地塞米松', 'mass effect', 'midline shift', 'cerebral edema', 'herniation'),),
    'driver_mutation_context': (('egfr', 'alk', 'ros1', 'kras', 'braf', 'her2', 'erbb2', 'met', 'ret', 'ntrk',
                                 '驱动基因', '基因检测', '靶向治疗', '奥希替尼', '阿美替尼', '伏美替尼',
                                 '阿来替尼', '洛拉替尼', '克唑替尼'),),
    'multiple_brain_metastases': (('多发脑转移', '多发转移', '颅内多发', '多灶',
                                   'multiple brain metastases', 'multiple intracranial'),),
    'eloquent_or_brainstem_lesion': (('脑干', '桥脑', '延髓', '中脑', '基底节', '丘脑', '功能区',
                                      '运动区', '语言区', '视神经', '视交叉',
                                      'brainstem', 'eloquent', 'pons', 'medulla', 'thalamus'),),
    'unknown_primary_or_unconfirmed_histology': (('原发灶不明', '病理未明确', '尚未取得病理', '未见原发灶',
                                                  '疑似转移', '待明确原发', 'unknown primary'),),
    'performance_status_context': (('kps', 'ecog', '体力状况', '功能状态', '一般情况差', '卧床', 'karnofsky'),),
    'bleeding_or_anticoagulation_risk': (('瘤卒中', '肿瘤出血', '颅内出血', '出血倾向', '抗凝', '华法林',
                                          '利伐沙班', '阿哌沙班', '低分子肝素', '阿司匹林', '氯吡格雷',
                                          'hemorrhage', 'anticoagul'),),
}

NEGATION_WINDOW_CHARS = 16
CLAUSE_DELIMITERS = re.compile(r'[。；;，,！!？?\n：:]')
NEGATION_CUE = re.compile(
    r'(?:否认|未见|未发现|未提示|未示|未行|未予|未接受|未使用|未服用|未曾|排除|除外|不考虑'
    r'|无明显|无明确|无既往|(?<!有)无(?!(?:症状|法|效|需)))'
    r'|\b(?:no|without|denies|denied|negative for|ruled out|no evidence of)\b',
    re.IGNORECASE,
)


def normalized(text):
    return normalize('NFKC', text).casefold()


def _is_negated_occurrence(text, start):
    prefix = text[max(0, start - NEGATION_WINDOW_CHARS):start]
    # Limit negation scope to the current clause preceding the matched term.
    parts = CLAUSE_DELIMITERS.split(prefix)
    clause_prefix = parts[-1] if parts else prefix
    return bool(NEGATION_CUE.search(clause_prefix))


def has_affirmative_term(text, term):
    """Return True if term appears at least once outside a preceding negation window."""
    if not term:
        return False
    pos = text.find(term)
    while pos != -1:
        if not _is_negated_occurrence(text, pos):
            return True
        pos = text.find(term, pos + 1)
    return False


def extract_clinical_tags(patient_text):
    text = normalized(patient_text)
    return {tag for tag, groups in TAG_TERMS.items()
            if all(any(has_affirmative_term(text, term) for term in group) for group in groups)}


def triggered_entries(pack, role, patient_text, top_k):
    text = normalized(patient_text)
    tags = extract_clinical_tags(patient_text)
    matches = []
    for entry in pack.entries:
        if entry.target_role != role:
            continue
        pattern = entry.trigger_pattern
        tag_count = len(tags.intersection(pattern.clinical_tags))
        if tag_count >= pattern.min_tag_matches or any(has_affirmative_term(text, normalized(term)) for term in pattern.keywords_any):
            matches.append((tag_count, entry))
    matches.sort(key=lambda row: (-row[0], -row[1].source_lineage.supporting_finding_count, row[1].memory_id))
    return [entry for _, entry in matches[:top_k]]


def reminder(entry):
    return {'memory_id': entry.memory_id, 'check_directive': entry.check_directive,
            'evidence_requirement': entry.evidence_requirement}
