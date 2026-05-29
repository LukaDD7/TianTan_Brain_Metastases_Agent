import json
import argparse
from typing import List

def resolve_triage_agents(flags: dict) -> List[str]:
    """
    Deterministic routing logic for MDT triage.
    Takes a dictionary of clinical flags and returns a list of required SA agent names.
    """
    agents = set()
    
    # 1. 影像科是保底必叫的（只要是脑转移疑似或确诊）
    # 在实际业务中，我们默认触发分诊的都是脑转移相关患者
    agents.add("imaging-specialist")
    
    # 2. 只要有脑部病灶，默认叫放疗科评估局部治疗
    if flags.get("has_cns_metastases", False) or flags.get("suspected_cns_metastases", False):
         agents.add("radiation-oncology-specialist")
         
    # 3. 如果有占位效应、中线移位或重度脑积水等急症风险，或者既往开颅术后有可疑术野复发，必须叫神外评估二次切除可行性
    if flags.get("has_mass_effect_or_hydrocephalus", False) or flags.get("is_postoperative_recurrence", False):
        agents.add("neurosurgery-specialist")
        
    # 4. 如果原发肿瘤明确，叫原发内科专家评估全身治疗和入脑药物
    if flags.get("primary_tumor_known", False):
        agents.add("primary-oncology-specialist")
        
    # 5. 分子病理 SA 有两类触发：
    #    a) 需要补检/复检/耐药机制检测；
    #    b) 病历已有可靶向 biomarker，需要解释靶点、药物证据与检测路径。
    if (
        flags.get("needs_molecular_testing", False)
        or flags.get("has_known_actionable_biomarker", False)
    ):
        agents.add("molecular-pathology-specialist")

    # 排序以保证输出的确定性
    return sorted(list(agents))

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Triage Resolver")
    parser.add_argument("--flags", type=str, required=True, help="JSON string of triage flags")
    args = parser.parse_args()
    
    try:
        flags_dict = json.loads(args.flags)
        agents = resolve_triage_agents(flags_dict)
        print(json.dumps({"required_agents": agents}))
    except Exception as e:
        print(json.dumps({"error": str(e)}))
        exit(1)
