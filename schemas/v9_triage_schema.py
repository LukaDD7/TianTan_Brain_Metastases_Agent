from pydantic import BaseModel, Field

class TriageIndicators(BaseModel):
    """
    V9 Triage Schema (Latent Space Output).
    The LLM is strictly confined to extracting these boolean flags from the text.
    It does NOT make routing decisions.
    """
    has_cns_metastases: bool = Field(
        description="True if the patient has confirmed or highly suspected brain/CNS metastases, including intracranial nodules/lesions being evaluated as CUP/metastatic disease even when the primary tumor is unknown."
    )
    primary_tumor_known: bool = Field(
        description="True if the primary cancer type (e.g., NSCLC, Breast, Melanoma) is diagnosed and known. False if it is a Cancer of Unknown Primary (CUP)."
    )
    has_mass_effect_or_hydrocephalus: bool = Field(
        description=(
            "True if imaging reports mention 'mass effect', 'midline shift', 'hydrocephalus', "
            "'herniation risk', lesions >3cm causing significant compression, or clinically "
            "significant edema/posterior fossa-brainstem risk with raised-intracranial-pressure "
            "or focal neurologic symptoms requiring neurosurgical review."
        )
    )
    needs_molecular_testing: bool = Field(
        description="True if molecular profiling is pending, incomplete, unavailable, or resistance/retesting is explicitly needed."
    )
    has_known_actionable_biomarker: bool = Field(
        description="True if the record already reports an actionable or therapy-relevant biomarker such as EGFR, ALK, ROS1, BRAF V600E, HER2, MET, RET, NTRK, MSI-H, TMB-high, BRCA, KRAS G12C, etc."
    )
    is_postoperative_recurrence: bool = Field(
        default=False,
        description="True if the patient has a history of prior brain surgery/craniotomy for brain metastases and now presents with a suspected local recurrence, cavity nodule, or enhancement in the surgical field requiring neurosurgical evaluation."
    )
