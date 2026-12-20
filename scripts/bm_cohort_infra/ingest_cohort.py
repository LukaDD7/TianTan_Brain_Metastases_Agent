#!/usr/bin/env python3
"""
TTBM V10.2 Cohort Ingestion, Entity Resolution & Leakage-Proof De-identification Infra.

Solves three structural issues in the raw hospital exports:
1. Unifies Surgery (raw.zip), Gamma Knife (伽马刀病历.zip), Medical Oncology (肿瘤内科病历.zip),
   and Imaging Reports (影像报告.zip) into a single canonical patient graph.
2. Resolves 1-to-many (住院号 <-> multiple 门诊号 from pre/post-2018 campus transition)
   BEFORE de-identification, merging inpatient + outpatient imaging folders per patient.
3. Enforces hardened de-identification (preserving real calendar dates) + strict
   cross-sectional anti-leakage separation (holding out index-visit surgery/discharge docs).

All patient-level outputs are written strictly under git-ignored `private/bm_cohort_v10_2/`.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import os
import random
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

DEFAULT_RAW_DIR = Path(
    "/Users/lucachangretta/Library/Containers/com.tencent.xinWeChat/Data/Documents/"
    "xwechat_files/wxid_ydxcxz5ejv1f22_3352/msg/file/2026-12"
)
DEFAULT_OUT_DIR = Path(
    "/Users/lucachangretta/Agent_Workspace/TiantanBM_Track_A_Reliability/private/bm_cohort_v10_2"
)

CLINICAL_ARCHIVES = [
    ("surgery", "raw.zip"),
    ("gamma_knife", "伽马刀病历.zip"),
    ("medical_oncology", "肿瘤内科病历.zip"),
]
IMAGING_ARCHIVE = "影像报告.zip"

# Regex patterns (hardened from collaborator's notebook)
FILENAME_VISIT_RE = re.compile(
    r"^([^_]+)_Visit(\d+)_(?:(\d{2})-(\d{2})-(\d{2})_([^_]+)_(.+)|FirstPage)\.html$",
    re.IGNORECASE,
)
MRN_HEADER_RE = re.compile(r"(?:住院号|住院号码|住院病历号|病案号)\s*[:：]\s*([A-Za-z0-9]{4,16})")
OUTP_HEADER_RE = re.compile(r"(?:门诊号|门诊号码|门诊病历号)\s*[:：]\s*([A-Za-z0-9]{4,16})")
ID18_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
ID15_RE = re.compile(r"(?<!\d)\d{15}(?!\d)")
MOBILE_RE = re.compile(r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d[-\s]?\d{4}[-\s]?\d{4}(?!\d)")
LANDLINE_RE = re.compile(r"(?<!\d)0\d{2,3}[-\s]?\d{7,8}(?!\d)")
LABELED_NAME_RE = re.compile(
    r"((?:患者姓名|姓名|联系人|家属姓名)\s*[:：]\s*)([\u4e00-\u9fff·]{2,6})"
)
DOCTOR_NAME_IN_TITLE_RE = re.compile(
    r"[\u4e00-\u9fff]{1,4}(?=(?:主任医师|副主任医师|主治医师|住院医师|医师|教授|主任(?![医师科])))"
)
DOCTOR_NAME_AFTER_COLON_RE = re.compile(
    r"((?:主任医师|副主任医师|主治医师|住院医师|管床医师|主诊医师|记录医师|签字医师|医师|医生签名|医师签名)[ \t]*[:：][ \t]*)([\u4e00-\u9fff]{2,4})(?=[ \t,;，；。\n]|$)"
)
MULTI_DOC_TOKEN_RE = re.compile(r"(?:\[医师\])+")
ADDRESS_RE = re.compile(
    r"((?:现住址|家庭住址|联系地址|通讯地址|户口地址|出生地|籍贯|详细地址|住址)\s*[:：]\s*)([^\n\r；;]{2,80})"
)

BM_KEYWORDS = (
    "脑转移", "颅内转移", "脑膜转移", "软脑膜转移", "脑实质转移",
    "转移性脑肿瘤", "转移性肿瘤", "颅内多发转移", "颅内占位.*转移",
)
BM_RE = re.compile("|".join(BM_KEYWORDS))

POST_DECISION_DOC_KEYWORDS = (
    "FirstPage", "病案首页", "手术记录", "术后", "出院", "麻醉",
    "术前讨论", "术前小结", "手术安全核查", "手术风险评估", "手术护理",
    "24小时入出院记录", "伽马刀-术前讨论", "伽玛刀-术前讨论", "伽玛刀手术", "伽马刀手术",
    "知情同意", "同意书", "死亡", "谈话记录", "授权委托", "自费", "输血", "病理报告",
    "查房记录", "日常病程", "阶段小结",
)
PRIOR_VISIT_EXCLUDED_KEYWORDS = (
    "FirstPage", "病案首页", "术前讨论", "术前小结", "伽马刀-术前讨论", "伽玛刀-术前讨论",
    "手术安全核查", "手术风险评估", "手术护理", "知情同意", "同意书", "谈话记录",
    "授权委托", "自费", "输血", "查房记录", "日常病程", "阶段小结", "术后日常病程",
)
PRE_DECISION_DOC_KEYWORDS = (
    "入院记录", "住院记录", "首次病程", "会诊", "转入记录", "腰椎穿刺", "腰穿",
)
ACTUAL_PROCEDURE_CUTOFF_RE = re.compile(
    r"手术记录|术后|麻醉记录|手术护理|伽[马玛]刀治疗|伽[马玛]刀手术|放射治疗记录|出院记录|出院小结|出院诊断|死亡记录"
)
ADMISSION_NOTE_RE = re.compile(r"入院记录|住院记录|首次病程|转入记录")
POST_OP_TEXT_LEAK_RE = re.compile(r"术后第\d+天|术后切口|开颅术后第|术后查房")

# Index-visit strict cross-sectional anti-leakage redaction (blinds treatment intent & ward label)
TREATMENT_PLAN_BLOCK_RE = re.compile(
    r"(?:初步)?(?:诊疗计划|治疗计划|治疗方案|处理意见)\s*[:：][\s\S]*?(?=(?:\n\s*(?:医生签名|医师签名|记录医师|上级医师|住院医师|主治医师|签字|===))|\Z)"
)
WARD_LINE_REDACT_RE = re.compile(
    r"((?:科别|科室|病区|入院科室|入院病区)\s*[:：]\s*)([^\n\r\t]{1,30})"
)
SURG_INTENT_NEUTRALIZE_PATTERNS = [
    (re.compile(r"(?:为求|欲行|为行|拟行|拟于近期行|拟|要求)(?:进一步)?手术(?:治疗)?"), "为求进一步诊治"),
    (re.compile(r"建议(?:行)?(?:外科)?手术(?:治疗)?(?:切除病变)?"), "建议进一步专科评估"),
    (re.compile(r"(?:就诊于|来)(?:我院)?(?:神经外科|神外|伽[马玛]刀科|肿瘤内科)(?:门诊)?"), "就诊于我院门诊"),
    (re.compile(r"(?:收入|收住)(?:我科|我病区|神经外科(?:肿瘤)?(?:病区|病房)?|神外(?:肿瘤)?|伽[马玛]刀(?:科|病区)?|肿瘤内科)"), "收住院"),
    (re.compile(r"(?:完善|行)(?:相关|必要|常规)?术前(?:必要|常规|相关|化验)?(?:检查|准备)"), "[术前计划信息已盲法遮蔽]"),
    (re.compile(r"未见明确手术禁忌"), "[术前评估信息已盲法遮蔽]"),
    (re.compile(r"(?:择期|限期|拟行|拟于[^\n，。；]{0,12}行)[^\n，。；]{0,16}(?:手术|切除术?|开颅|伽[马玛]刀|活检|放疗|化疗)"), "[术前计划信息已盲法遮蔽]"),
    (re.compile(r"(?:有|具备|存在|评估)手术指征"), "[术前计划信息已盲法遮蔽]"),
    (re.compile(r"术后可能出现[^\n。；]*"), "[术前谈话信息已盲法遮蔽]"),
    (re.compile(r"(?:提交术前讨论|交待手术风险|全麻下行[^\n，。；]{0,20})"), "[术前计划信息已盲法遮蔽]"),
]


def neutralize_doc_title(doc_title: str, is_index_visit: bool) -> str:
    """Remove department-specific suffixes from admission note titles to prevent specialty priming."""
    if is_index_visit:
        if "入院记录" in doc_title or "住院记录" in doc_title:
            return "入院记录"
        if "首次病程" in doc_title:
            return "首次病程记录"
    return re.sub(r"[-－—](?:神经外科[^\s]*|神外[^\s]*|神经肿瘤[^\s]*|伽[马玛]刀[^\s]*|肿瘤内科[^\s]*)", "", doc_title)


def blind_index_visit_text(text: str) -> str:
    """Strip index-visit treatment plan blocks, ward headers, and surgical-intent phrasing."""
    s = TREATMENT_PLAN_BLOCK_RE.sub("诊疗计划：[当次诊疗计划已盲法遮蔽]", text)
    s = WARD_LINE_REDACT_RE.sub(r"\1[科室已盲法遮蔽]", s)
    for rx, repl in SURG_INTENT_NEUTRALIZE_PATTERNS:
        s = rx.sub(repl, s)
    return s


def decode_zip_name(info: zipfile.ZipInfo) -> str:
    name = info.filename
    if not (info.flag_bits & 0x800):
        for enc in ("gbk", "utf-8"):
            try:
                return name.encode("cp437").decode(enc)
            except Exception:
                pass
    return name


def decode_html_bytes(raw: bytes) -> str:
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except Exception:
            pass
    return raw.decode("utf-8", errors="ignore")


def html_to_clean_text(raw_html: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
    text = re.sub(r"<(?:br|p|div|tr|li|h[1-6])[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t\u3000]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def read_xlsx_imaging_rows(xlsx_bytes: bytes) -> List[Tuple[str, str]]:
    """Pure-stdlib reader for 检查报告汇总.xlsx (['检查日期', '检查报告'])."""
    rows_out: List[Tuple[str, str]] = []
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as z:
        sst: List[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            for si in root.findall(".//s:si", ns):
                sst.append("".join(t.text or "" for t in si.findall(".//s:t", ns)))
        if "xl/worksheets/sheet1.xml" not in z.namelist():
            return rows_out
        root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        all_rows = root.findall(".//s:sheetData/s:row", ns)
        for idx, row in enumerate(all_rows):
            vals: List[str] = []
            for c in row.findall("s:c", ns):
                t = c.attrib.get("t")
                if t == "inlineStr":
                    vals.append("".join(x.text or "" for x in c.findall(".//s:t", ns)).strip())
                else:
                    v = c.find("s:v", ns)
                    if v is None or v.text is None:
                        vals.append("")
                    elif t == "s":
                        vals.append(sst[int(v.text)].strip())
                    else:
                        vals.append(v.text.strip())
            if idx == 0 and vals and ("日期" in vals[0] or "检查" in vals[0]):
                continue
            if len(vals) >= 2 and (vals[0] or vals[1]):
                rows_out.append((vals[0], vals[1]))
    return rows_out


def normalize_date_str(raw_date: str) -> Optional[str]:
    if not raw_date:
        return None
    m = re.search(r"(20\d{2}|19\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})", raw_date)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1990 <= y <= 2030 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return None


def desensitize_clinical_text(
    text: str,
    mrn: str,
    outp_ids: Set[str],
    patient_names: Set[str],
) -> Tuple[str, List[str]]:
    """Hardened de-identification preserving real calendar dates."""
    s = text
    # 1. Extract any additional labeled names in this text
    local_names = set(patient_names)
    for m in LABELED_NAME_RE.finditer(s):
        cand = m.group(2).strip()
        if 2 <= len(cand) <= 5 and cand not in {"未知", "不详", "无", "本人", "患者"}:
            local_names.add(cand)
    # 2. Mask labeled names, addresses, phones, IDs
    s = LABELED_NAME_RE.sub(r"\1[姓名]", s)
    for nm in sorted(local_names, key=len, reverse=True):
        s = s.replace(nm, "[姓名]")
    s = ADDRESS_RE.sub(r"\1[地址]", s)
    s = ID18_RE.sub("[身份证号]", s)
    s = ID15_RE.sub("[身份证号]", s)
    s = MOBILE_RE.sub("[电话]", s)
    s = LANDLINE_RE.sub("[电话]", s)
    s = MRN_HEADER_RE.sub("住院号:[住院号]", s)
    s = OUTP_HEADER_RE.sub("门诊号:[门诊号]", s)
    if mrn and len(mrn) >= 4:
        s = re.sub(rf"(?<!\d){re.escape(mrn)}(?!\d)", "[住院号]", s)
    for oid in outp_ids:
        if oid and len(oid) >= 4:
            s = re.sub(rf"(?<!\d){re.escape(oid)}(?!\d)", "[门诊号]", s)
    # 3. Mask attending physician names attached to titles (both prefix and colon-suffix)
    s = DOCTOR_NAME_IN_TITLE_RE.sub("[医师]", s)
    s = DOCTOR_NAME_AFTER_COLON_RE.sub(r"\1[医师]", s)
    s = MULTI_DOC_TOKEN_RE.sub("[医师]", s)
    # 4. Residual check
    issues: List[str] = []
    if mrn and len(mrn) >= 5 and re.search(rf"(?<!\d){re.escape(mrn)}(?!\d)", s):
        issues.append("residual_mrn")
    for oid in outp_ids:
        if oid and len(oid) >= 6 and re.search(rf"(?<!\d){re.escape(oid)}(?!\d)", s):
            issues.append("residual_outp_id")
            break
    if ID18_RE.search(s):
        issues.append("residual_id18")
    if MOBILE_RE.search(s):
        issues.append("residual_mobile")
    return s, issues


def classify_doc_timing(doc_title: str) -> str:
    for k in POST_DECISION_DOC_KEYWORDS:
        if k in doc_title:
            return "post_decision_held_out"
    for k in PRE_DECISION_DOC_KEYWORDS:
        if k in doc_title:
            return "pre_decision_allowed"
    return "other_review_needed"


def run_ingestion(
    raw_dir: Path,
    out_dir: Path,
    pilot_n: int = 60,
    seed: int = 20261219,
    min_year: Optional[int] = None,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)

    # Canonical patient table keyed by unique MRN (住院号)
    patients: Dict[str, dict] = {}
    outp_to_mrns: Dict[str, Set[str]] = defaultdict(set)
    archive_stats: Dict[str, dict] = {}

    def ensure_patient(mrn: str) -> dict:
        if mrn not in patients:
            patients[mrn] = {
                "mrn": mrn,
                "outp_ids": set(),
                "names": set(),
                "sources": set(),
                "visits": defaultdict(list),  # visit_num -> list of doc metadata
                "bm_visits": set(),
                "years": set(),
                "imaging_folders": [],  # (folder_name, match_type)
                "imaging_reports_count": 0,
                "doc_count": 0,
            }
        return patients[mrn]

    # === PASS 1: Scan all 3 clinical archives for Entity Resolution ===
    for src_label, zip_name in CLINICAL_ARCHIVES:
        zpath = raw_dir / zip_name
        if not zpath.exists():
            archive_stats[src_label] = {"exists": False}
            continue
        parsed_files = 0
        unmatched_files = 0
        src_mrns: Set[str] = set()
        with zipfile.ZipFile(zpath, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                full_name = decode_zip_name(info)
                bn = os.path.basename(full_name)
                if not bn.endswith(".html") or bn.startswith(".") or "__MACOSX" in full_name:
                    continue
                m = FILENAME_VISIT_RE.match(bn)
                if not m:
                    unmatched_files += 1
                    continue
                mrn, visit_s, yy, mm, dd, _hh, doc_title = m.groups()
                visit_num = int(visit_s)
                doc_date = f"20{yy}-{mm}-{dd}" if yy else None
                doc_title = doc_title or "FirstPage"
                parsed_files += 1
                src_mrns.add(mrn)

                pt = ensure_patient(mrn)
                pt["sources"].add(src_label)
                pt["doc_count"] += 1
                if doc_date:
                    pt["years"].add(doc_date[:4])

                # Read HTML header to link 门诊号 & detect BM mention
                raw_html = decode_html_bytes(zf.read(info))
                clean_txt = html_to_clean_text(raw_html)
                head_slice = clean_txt[:1500]
                for om in OUTP_HEADER_RE.finditer(head_slice):
                    oid = om.group(1).strip()
                    if oid and oid != mrn:
                        pt["outp_ids"].add(oid)
                        outp_to_mrns[oid].add(mrn)
                for nm in LABELED_NAME_RE.finditer(head_slice):
                    cand = nm.group(2).strip()
                    if 2 <= len(cand) <= 5 and cand not in {"未知", "不详", "无", "本人", "患者"}:
                        pt["names"].add(cand)

                has_bm = bool(BM_RE.search(clean_txt))
                if has_bm:
                    pt["bm_visits"].add(visit_num)

                pt["visits"][visit_num].append({
                    "archive": zip_name,
                    "source_dept": src_label,
                    "zip_entry": info.filename,
                    "doc_date": doc_date,
                    "doc_title": DOCTOR_NAME_IN_TITLE_RE.sub("[医师]", doc_title),
                    "timing_bucket": classify_doc_timing(doc_title),
                    "has_bm_mention": has_bm,
                })

        archive_stats[src_label] = {
            "exists": True,
            "zip_name": zip_name,
            "parsed_html_files": parsed_files,
            "unmatched_files": unmatched_files,
            "unique_patients": len(src_mrns),
        }

    # Check any outpatient ID collision across >1 MRNs
    outp_collisions = {oid: len(mrns) for oid, mrns in outp_to_mrns.items() if len(mrns) > 1}
    multi_outp_patients = sum(1 for pt in patients.values() if len(pt["outp_ids"]) >= 2)

    # === PASS 2: Link 影像报告.zip (inpatient + outpatient folders) ===
    img_zpath = raw_dir / IMAGING_ARCHIVE
    img_folder_xlsx: Dict[str, str] = {}
    img_folder_html_counts: Counter = Counter()
    with zipfile.ZipFile(img_zpath, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            full_name = decode_zip_name(info)
            if "__MACOSX" in full_name or os.path.basename(full_name).startswith("~$"):
                continue
            parts = [x for x in full_name.split("/") if x]
            if len(parts) < 3:
                continue
            folder = parts[1]
            if full_name.endswith("检查报告汇总.xlsx"):
                img_folder_xlsx[folder] = info.filename
            elif full_name.endswith(".html"):
                img_folder_html_counts[folder] += 1

    all_img_folders = sorted(set(img_folder_xlsx.keys()) | set(img_folder_html_counts.keys()))
    linked_inpatient = 0
    linked_outpatient = 0
    unmatched_img_folders = 0
    ambiguous_img_folders = 0

    for folder in all_img_folders:
        m = re.match(r"^patient_([A-Za-z0-9]+)$", folder)
        if not m:
            unmatched_img_folders += 1
            continue
        fid = m.group(1)
        if fid in patients:
            patients[fid]["imaging_folders"].append((folder, "inpatient_mrn"))
            linked_inpatient += 1
        elif fid in outp_to_mrns:
            mrn_set = outp_to_mrns[fid]
            if len(mrn_set) == 1:
                mrn = next(iter(mrn_set))
                patients[mrn]["imaging_folders"].append((folder, "outpatient_id"))
                linked_outpatient += 1
            else:
                ambiguous_img_folders += 1
        else:
            unmatched_img_folders += 1

    # Assign deterministic anonymous IDs (BM-PT-0001 ...)
    sorted_mrns = sorted(
        patients.keys(),
        key=lambda x: hashlib.sha256(f"TTBM_V10_2::{x}".encode("utf-8")).hexdigest(),
    )
    mrn_to_anon = {mrn: f"BM-PT-{i:04d}" for i, mrn in enumerate(sorted_mrns, 1)}

    # Save strictly offline ID map (NEVER commit or send to LLM)
    offline_map = {
        mrn_to_anon[mrn]: {
            "mrn": mrn,
            "outp_ids": sorted(patients[mrn]["outp_ids"]),
            "sources": sorted(patients[mrn]["sources"]),
            "imaging_folders": patients[mrn]["imaging_folders"],
        }
        for mrn in sorted_mrns
    }
    (out_dir / "offline_id_map.json").write_text(
        json.dumps(offline_map, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Compute rich aggregate stats (100% PHI-free)
    dept_combo_counts = Counter(
        "+".join(sorted(pt["sources"])) for pt in patients.values()
    )
    pts_with_any_img = [mrn for mrn, pt in patients.items() if pt["imaging_folders"]]
    pts_with_both_img = [
        mrn for mrn, pt in patients.items()
        if any(t == "inpatient_mrn" for _, t in pt["imaging_folders"])
        and any(t == "outpatient_id" for _, t in pt["imaging_folders"])
    ]
    pts_with_bm = [mrn for mrn, pt in patients.items() if pt["bm_visits"]]
    eligible_bm_with_img = [
        mrn for mrn in pts_with_any_img
        if patients[mrn]["bm_visits"]
    ]

    # === PASS 3: Export Clean De-identified Cases (with strict anti-leakage & pre-op window) ===
    pilot_candidates = []
    with zipfile.ZipFile(img_zpath, "r") as img_zf:
        for mrn in eligible_bm_with_img:
            pt = patients[mrn]
            # Find earliest BM visit that has at least 1 pre-decision doc
            bm_visits_sorted = sorted(pt["bm_visits"])
            index_visit = None
            for v in bm_visits_sorted:
                vdocs = pt["visits"][v]
                if any(d["timing_bucket"] == "pre_decision_allowed" for d in vdocs):
                    index_visit = v
                    break
            if index_visit is None:
                continue
            vdocs = pt["visits"][index_visit]
            vdates = sorted(d["doc_date"] for d in vdocs if d["doc_date"])
            if not vdates:
                continue
            index_date = vdates[0]
            if min_year is not None and int(index_date[:4]) < min_year:
                continue

            # Detect earliest ACTUAL procedure/discharge date (NOT admission-day admin forms)
            idx_proc_dates = sorted(
                d["doc_date"] for d in vdocs
                if d["doc_date"] and ACTUAL_PROCEDURE_CUTOFF_RE.search(d["doc_title"])
            )
            surgery_cutoff_date = idx_proc_dates[0] if idx_proc_dates else None
            if surgery_cutoff_date is not None and surgery_cutoff_date > index_date:
                img_cutoff_date = (
                    datetime.strptime(surgery_cutoff_date, "%Y-%m-%d") - timedelta(days=1)
                ).strftime("%Y-%m-%d")
            else:
                img_cutoff_date = index_date

            # Parse imaging reports from linked folders
            img_reports = []
            for folder, match_type in pt["imaging_folders"]:
                xlsx_entry = img_folder_xlsx.get(folder)
                if not xlsx_entry:
                    continue
                for rdate, rtext in read_xlsx_imaging_rows(img_zf.read(xlsx_entry)):
                    nd = normalize_date_str(rdate)
                    img_reports.append({
                        "date": nd,
                        "raw_date": rdate,
                        "source_folder_type": match_type,
                        "text": rtext,
                    })
            pre_img = [r for r in img_reports if r["date"] and r["date"] <= img_cutoff_date]
            post_img = [r for r in img_reports if not r["date"] or r["date"] > img_cutoff_date]
            if not pre_img:
                continue
            pilot_candidates.append({
                "mrn": mrn,
                "anon_id": mrn_to_anon[mrn],
                "index_visit": index_visit,
                "index_date": index_date,
                "clinical_as_of": img_cutoff_date,
                "surgery_cutoff_date": surgery_cutoff_date,
                "index_year": index_date[:4],
                "sources": sorted(pt["sources"]),
                "has_both_img": mrn in set(pts_with_both_img),
                "gained_preop_imaging": any(r["date"] > index_date for r in pre_img),
                "pre_img_count": len(pre_img),
                "post_img_count": len(post_img),
                "pre_img": pre_img,
                "post_img": post_img,
            })

    # Export all eligible cases when pilot_n <= 0, otherwise deterministic subset
    if pilot_n <= 0:
        selected = sorted(pilot_candidates, key=lambda x: (x["index_date"], x["anon_id"]))
    else:
        rng = random.Random(seed)
        pilot_candidates.sort(key=lambda x: (not x["has_both_img"], x["anon_id"]))
        rng.shuffle(pilot_candidates)
        selected = pilot_candidates[: min(pilot_n, len(pilot_candidates))]

    # Open clinical zips once to materialize de-identified JSONs for selected cases
    open_zips = {
        zip_name: zipfile.ZipFile(raw_dir / zip_name, "r")
        for _, zip_name in CLINICAL_ARCHIVES
        if (raw_dir / zip_name).exists()
    }
    cases_dir = out_dir / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)

    exported_cases = []
    residual_failures = 0
    zero_doc_rejected = 0
    zero_img_rejected = 0
    post_op_text_filtered_docs = 0

    try:
        for cand in selected:
            mrn = cand["mrn"]
            anon_id = cand["anon_id"]
            pt = patients[mrn]
            idx_v = cand["index_visit"]
            idx_date = cand["index_date"]
            as_of_date = cand["clinical_as_of"]
            surgery_cutoff_date = cand["surgery_cutoff_date"]

            input_docs = []
            held_out_docs = []
            case_residual_issues = []
            seen_doc_keys: Set[Tuple[int, Optional[str], str, str]] = set()

            for vnum in sorted(pt["visits"].keys()):
                for dmeta in pt["visits"][vnum]:
                    raw_html = decode_html_bytes(open_zips[dmeta["archive"]].read(dmeta["zip_entry"]))
                    clean_txt = html_to_clean_text(raw_html)
                    deid_txt, issues = desensitize_clinical_text(
                        clean_txt, mrn, pt["outp_ids"], pt["names"]
                    )
                    if issues:
                        case_residual_issues.extend(issues)
                    # Deduplicate identical documents across surgery / gamma_knife / medical_oncology archives
                    doc_key = (
                        vnum,
                        dmeta["doc_date"],
                        dmeta["doc_title"],
                        hashlib.sha256(deid_txt.encode("utf-8")).hexdigest()[:16],
                    )
                    if doc_key in seen_doc_keys:
                        continue
                    seen_doc_keys.add(doc_key)

                    doc_obj = {
                        "visit": vnum,
                        "source_dept": dmeta["source_dept"],
                        "doc_date": dmeta["doc_date"],
                        "doc_title": dmeta["doc_title"],
                        "timing_bucket": dmeta["timing_bucket"],
                        "text": deid_txt,
                    }
                    ddate = dmeta["doc_date"]
                    # Global calendar-date hard barrier: NEVER allow any doc dated after clinical_as_of
                    if ddate is not None and ddate > as_of_date:
                        held_out_docs.append(doc_obj)
                    elif vnum < idx_v:
                        # Prior hospitalizations: retain clinical history, drop pre-op conference/admin noise
                        if any(k in dmeta["doc_title"] for k in PRIOR_VISIT_EXCLUDED_KEYWORDS):
                            held_out_docs.append(doc_obj)
                        else:
                            doc_obj["doc_title"] = neutralize_doc_title(doc_obj["doc_title"], is_index_visit=False)
                            doc_obj["visit_role"] = "prior_history"
                            input_docs.append(doc_obj)
                    elif vnum == idx_v:
                        if dmeta["timing_bucket"] != "pre_decision_allowed":
                            held_out_docs.append(doc_obj)
                        else:
                            is_adm_note = bool(ADMISSION_NOTE_RE.search(dmeta["doc_title"]))
                            has_postop_text = (not is_adm_note) and bool(POST_OP_TEXT_LEAK_RE.search(deid_txt))
                            if has_postop_text:
                                post_op_text_filtered_docs += 1
                                held_out_docs.append(doc_obj)
                            elif surgery_cutoff_date is not None and surgery_cutoff_date == idx_date:
                                if (ddate is None or ddate == idx_date) and is_adm_note:
                                    doc_obj["doc_title"] = neutralize_doc_title(doc_obj["doc_title"], is_index_visit=True)
                                    doc_obj["text"] = blind_index_visit_text(doc_obj["text"])
                                    doc_obj["visit_role"] = "index_visit"
                                    input_docs.append(doc_obj)
                                else:
                                    held_out_docs.append(doc_obj)
                            else:
                                if ddate is None or ddate <= as_of_date:
                                    doc_obj["doc_title"] = neutralize_doc_title(doc_obj["doc_title"], is_index_visit=True)
                                    doc_obj["text"] = blind_index_visit_text(doc_obj["text"])
                                    doc_obj["visit_role"] = "index_visit"
                                    input_docs.append(doc_obj)
                                else:
                                    held_out_docs.append(doc_obj)
                    else:
                        held_out_docs.append(doc_obj)

            # De-identify imaging reports (deduplicated by date + text hash)
            deid_pre_img = []
            seen_img = set()
            for r in cand["pre_img"]:
                txt, issues = desensitize_clinical_text(r["text"], mrn, pt["outp_ids"], pt["names"])
                if issues:
                    case_residual_issues.extend(issues)
                ik = (r["date"], hashlib.sha256(txt.encode("utf-8")).hexdigest()[:16])
                if ik in seen_img:
                    continue
                seen_img.add(ik)
                deid_pre_img.append({
                    "date": r["date"],
                    "source_folder_type": r["source_folder_type"],
                    "text": txt,
                })
            deid_post_img = []
            for r in cand["post_img"]:
                txt, issues = desensitize_clinical_text(r["text"], mrn, pt["outp_ids"], pt["names"])
                if issues:
                    case_residual_issues.extend(issues)
                ik = (r["date"], hashlib.sha256(txt.encode("utf-8")).hexdigest()[:16])
                if ik in seen_img:
                    continue
                seen_img.add(ik)
                deid_post_img.append({
                    "date": r["date"],
                    "source_folder_type": r["source_folder_type"],
                    "text": txt,
                })

            # Hard quality & zero-PHI invariants
            if case_residual_issues:
                residual_failures += 1
                continue
            if not input_docs:
                zero_doc_rejected += 1
                continue
            if not deid_pre_img:
                zero_img_rejected += 1
                continue

            mdt_payload = {
                "case_id": anon_id,
                "admission_date": idx_date,
                "clinical_as_of": as_of_date,
                "index_visit": idx_v,
                "source_departments": cand["sources"],
                "pre_decision_clinical_docs": input_docs,
                "pre_decision_imaging_reports": deid_pre_img,
            }
            payload_bytes = json.dumps(mdt_payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
            input_sha = hashlib.sha256(payload_bytes).hexdigest()

            cdir = cases_dir / anon_id
            cdir.mkdir(parents=True, exist_ok=True)
            (cdir / "mdt_input.json").write_bytes(payload_bytes)

            # Also render a clean UTF-8 .txt clinical brief (NO specialty/department leakage header)
            txt_parts = [
                f"病例编号：{anon_id}",
                f"就诊日期：{idx_date}",
                f"临床决策基准日期（clinical_as_of）：{as_of_date}",
                "",
                "=== 一、决策前临床病历记录 ===",
            ]
            for d in input_docs:
                role_tag = "既往病史" if d.get("visit_role") == "prior_history" else "当次就诊"
                txt_parts.append(f"\n--- [{role_tag} Visit {d['visit']} | {d['doc_date'] or '日期未明'} | {d['doc_title']}] ---\n{d['text']}")
            txt_parts.append("\n=== 二、决策前影像及辅助检查报告 ===")
            for r in sorted(deid_pre_img, key=lambda x: x["date"] or ""):
                txt_parts.append(f"\n--- [影像检查 | {r['date'] or '日期未明'} | {r['source_folder_type']}] ---\n{r['text']}")
            txt_body = "\n".join(txt_parts).strip() + "\n"
            txt_dir = out_dir / "v10_2_txt_cases"
            txt_dir.mkdir(parents=True, exist_ok=True)
            (txt_dir / f"{anon_id}.txt").write_text(txt_body, encoding="utf-8")

            (cdir / "held_out_reference.json").write_text(
                json.dumps({
                    "case_id": anon_id,
                    "index_visit": idx_v,
                    "admission_date": idx_date,
                    "clinical_as_of": as_of_date,
                    "surgery_cutoff_date": surgery_cutoff_date,
                    "held_out_clinical_docs": held_out_docs,
                    "post_index_imaging_reports": deid_post_img,
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            exported_cases.append({
                "case_id": anon_id,
                "input_sha256": input_sha,
                "txt_sha256": hashlib.sha256(txt_body.encode("utf-8")).hexdigest(),
                "admission_date": idx_date,
                "clinical_as_of": as_of_date,
                "surgery_cutoff_date": surgery_cutoff_date,
                "index_year": cand["index_year"],
                "source_departments": cand["sources"],
                "gained_preop_imaging": cand["gained_preop_imaging"],
                "pre_clinical_doc_count": len(input_docs),
                "pre_imaging_count": len(deid_pre_img),
                "held_out_doc_count": len(held_out_docs),
                "post_imaging_count": len(deid_post_img),
            })
    finally:
        for zf in open_zips.values():
            zf.close()

    # Build 3-way disjoint split manifest (40% DEV / 25% VAL / 35% TEST)
    n_exp = len(exported_cases)
    n_dev = int(round(n_exp * 0.40))
    n_val = int(round(n_exp * 0.25))
    split_manifest = {
        "schema_version": "ttbm_v10_3_pool_v1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "seed": seed,
        "min_year": min_year,
        "total_exported_cases": n_exp,
        "splits": {
            "DEV_EVOLUTION": exported_cases[:n_dev],
            "VAL_GATE": exported_cases[n_dev : n_dev + n_val],
            "TEST_HELD_OUT": exported_cases[n_dev + n_val :],
        },
    }
    (out_dir / "cohort_split_manifest.json").write_text(
        json.dumps(split_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    year_dist = dict(sorted(Counter(c["index_year"] for c in exported_cases).items()))
    dept_dist = dict(Counter("+".join(c["source_departments"]) for c in exported_cases).most_common())
    gained_preop_img_count = sum(1 for c in exported_cases if c["gained_preop_imaging"])

    summary = {
        "archive_stats": archive_stats,
        "total_unique_patients_all_archives": len(patients),
        "department_overlap": dict(dept_combo_counts.most_common()),
        "patients_with_multi_outp_ids_2018_shift": multi_outp_patients,
        "outp_id_collisions_across_mrns": len(outp_collisions),
        "imaging_linkage": {
            "total_imaging_folders": len(all_img_folders),
            "linked_via_inpatient_mrn": linked_inpatient,
            "linked_via_outpatient_id": linked_outpatient,
            "total_linked_folders": linked_inpatient + linked_outpatient,
            "ambiguous_folders": ambiguous_img_folders,
            "unmatched_folders": unmatched_img_folders,
            "patients_with_any_imaging": len(pts_with_any_img),
            "patients_with_both_inpatient_and_outpatient_imaging": len(pts_with_both_img),
        },
        "clinical_eligibility": {
            "patients_with_bm_mention": len(pts_with_bm),
            "bm_patients_with_linked_imaging": len(eligible_bm_with_img),
            "bm_patients_with_pre_index_imaging_and_docs": len(pilot_candidates),
            "pilot_exported_clean": len(exported_cases),
            "pilot_rejected_residual_phi": residual_failures,
            "pilot_rejected_zero_pre_docs": zero_doc_rejected,
            "pilot_rejected_zero_pre_img": zero_img_rejected,
            "post_op_text_filtered_docs": post_op_text_filtered_docs,
            "cases_gaining_preop_imaging": gained_preop_img_count,
            "exported_year_distribution": year_dist,
            "exported_dept_distribution": dept_dist,
            "split_counts": {k: len(v) for k, v in split_manifest["splits"].items()},
        },
    }
    (out_dir / "cohort_inventory_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


def main():
    parser = argparse.ArgumentParser(description="TTBM V10.3 Multi-Archive Cohort Ingestion")
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--pilot-n", type=int, default=60, help="0 = export all eligible cases")
    parser.add_argument("--min-year", type=int, default=None, help="Optional minimum index year (e.g. 2020)")
    args = parser.parse_args()
    summary = run_ingestion(args.raw_dir, args.out_dir, pilot_n=args.pilot_n, min_year=args.min_year)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
