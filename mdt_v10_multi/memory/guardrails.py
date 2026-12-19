from __future__ import annotations

import re
from pathlib import Path
from unicodedata import normalize

from pydantic import ValidationError

from ..transport import decode_json, fingerprint
from .injector import TAG_TERMS
from .schema import FrozenMemoryPack

PATIENT_DETAIL = re.compile(
    r'(?<!\d)\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?!\d)|\d{4}年\d{1,2}月\d{1,2}日'
    r'|\bcase[_ -][0-9]+\b|(?<![A-Za-z0-9])[PE][0-9]{4}(?![0-9])'
    r'|(?:住院号|病案号|病历号|门诊号|就诊号|身份证号|MRN)\s*(?:[:：#]|为)?\s*[A-Za-z-]*\d'
    r'|(?:患者姓名|姓名|患者名)\s*(?:[:：]|为)\s*[\u3400-\u9fff]{2,4}'
    r'|(?:患者|病人)\s*(?:[:：]|名叫|名为)\s*[\u3400-\u9fff]{2,4}(?=[\s，,。；;]|$)'
    r'|(?:患者|病人)\s*[\u3400-\u9fff]{1,3}(?:某某|某|先生|女士)(?=[\s，,。；;]|$)'
    r'|(?:患者|病人)\s*[赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦许何吕张孔曹严华金魏陶姜谢林黄罗高郭梁宋唐刘徐胡朱][\u3400-\u9fff]{1,2}(?=[\s，,。；;]|$)'
    r'|(?:住院号|病案号|病历号|门诊号|就诊号|身份证号)\s*(?:[:：#]|为)?\s*[A-Za-z]{2,}-[A-Za-z0-9-]+'
    r'|(?<![A-Za-z0-9])[0-9]{8,18}(?![A-Za-z0-9])',
    re.IGNORECASE,
)
PRESCRIPTION = re.compile(
    r'推荐首选|应当给予|必须给予|建议采用|建议使用|直接给予|首选(?:使用|给予|方案)'
    r'|(?<!仅)(?<!否)(?:报告|显示|表明|提示|达到|可达|具有).{0,6}(?:有效率|应答率|缓解率|中位\s*(?:OS|PFS|生存期))'
    r'|(?:有效率|应答率|缓解率|中位\s*(?:OS|PFS|生存期))\s*(?:为|达|约|超过|高于|低于|[:=])\s*\d+'
    r'|(?:有效率|应答率|缓解率).{0,6}(?:高|低|优|佳|显著)'
    r'|\b(?:ORR|DCR|PFS|OS|DOR)\s*(?:为|达|约|[:=])?\s*\d+(?:\.\d+)?\s*(?:%|个月|月|months?)'
    r'|\b(?:overall response rate|median\s+(?:OS|PFS|overall survival))\s*(?:is|was|of|=|:)\s*\d+'
    r'|\b(?:administer|prescribe)\b',
    re.IGNORECASE,
)


def validate_memory_entry_ebm(entry):
    """Apply the lexical privacy and prescribing boundary to every injectable field."""
    if set(entry.trigger_pattern.clinical_tags) - TAG_TERMS.keys():
        raise RuntimeError('trigger uses a tag outside the deterministic vocabulary')
    fields = {
        'check_directive': [entry.check_directive],
        'evidence_requirement': [entry.evidence_requirement],
        'trigger_pattern': [*entry.trigger_pattern.clinical_tags, *entry.trigger_pattern.keywords_any],
    }
    for field, values in fields.items():
        for value in values:
            text = normalize('NFKC', value)
            if PATIENT_DETAIL.search(text):
                raise RuntimeError(f'{field}: patient detail or run-local source reference')
            if 'mem-' in text.casefold():
                raise RuntimeError(f'{field}: memory used as a reference')
            if PRESCRIPTION.search(text):
                raise RuntimeError(f'{field}: prescribing language or efficacy assertion')


def validate_memory_pack_integrity(pack, eval_case_sha256s):
    if pack.frozen is not True:
        raise RuntimeError('audit memory pack must be frozen')
    if fingerprint(pack.model_dump(mode='json', exclude={'pack_sha256'})) != pack.pack_sha256:
        raise RuntimeError('audit memory pack SHA-256 mismatch')
    if set(eval_case_sha256s).intersection(pack.dev_case_sha256s):
        raise RuntimeError('evaluation input was used in DEV_EVOLUTION')
    if len(set(pack.dev_case_sha256s)) != len(pack.dev_case_sha256s):
        raise RuntimeError('duplicate DEV case hash in audit memory pack')
    if len({entry.memory_id for entry in pack.entries}) != len(pack.entries):
        raise RuntimeError('duplicate memory ID in audit memory pack')
    for entry in pack.entries:
        validate_memory_entry_ebm(entry)


def load_memory_pack(path: Path | None, eval_case_sha256s=()) -> FrozenMemoryPack:
    if path is None:
        raise RuntimeError('audit_memory requires --memory-pack')
    try:
        pack = FrozenMemoryPack.model_validate(decode_json(path.read_bytes()))
    except (OSError, ValueError, ValidationError) as exc:
        raise RuntimeError('invalid audit memory pack') from exc
    validate_memory_pack_integrity(pack, eval_case_sha256s)
    return pack


def freeze_pack(**content):
    pack = FrozenMemoryPack(**content, frozen=True, pack_sha256='0' * 64)
    return pack.model_copy(update={
        'pack_sha256': fingerprint(pack.model_dump(mode='json', exclude={'pack_sha256'})),
    })
