# /// script
# requires-python = ">=3.11"
# dependencies = ["reportlab", "python-docx", "openpyxl", "pypdfium2", "pillow"]
# ///
"""Generate a synthetic clinical-document corpus for CDEW testing.

Every patient, clinician, facility and value here is fictional. The corpus
covers each classifier taxonomy type in several formats (text-layer PDF,
scanned PDF, PNG/JPG scans, DOCX, XLSX, TXT, Markdown), plus multi-label
documents and one that should land in the human-classification queue.

Run:  uv run test-corpus/generate.py
Out:  test-corpus/documents/*  +  test-corpus/manifest.json (expected labels, key facts)
"""
import io
import json
import random
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "documents"
BANNER = "SYNTHETIC TEST DOCUMENT - fictional patient, not real health data"

PATIENTS = {
    "P1": {"name": "Marta Kovacs", "dob": "1958-03-14", "sex": "Female", "mrn": "SYN-100231", "dx": "multiple myeloma"},
    "P2": {"name": "Diane Okafor", "dob": "1971-09-02", "sex": "Female", "mrn": "SYN-100458", "dx": "breast cancer"},
    "P3": {"name": "Robert Lindqvist", "dob": "1949-11-27", "sex": "Male", "mrn": "SYN-100772", "dx": "CLL"},
    "P4": {"name": "Samuel Ortega", "dob": "1963-06-08", "sex": "Male", "mrn": "SYN-100915", "dx": "follicular lymphoma"},
    "P5": {"name": "Henry Baptiste", "dob": "1955-01-19", "sex": "Male", "mrn": "SYN-101104", "dx": "mantle cell lymphoma"},
}

FAC = {
    "riverbend": ("Riverbend Cancer Center", "1200 Larkspur Avenue, Springfield  |  Tel (555) 010-4400"),
    "northgate": ("Northgate Clinical Laboratory", "88 Industrial Parkway, Springfield  |  CLIA 99D9999999 (fictional)"),
    "lakeshore": ("Lakeshore Pathology Associates", "410 Harbor Road, Suite 2, Springfield  |  Tel (555) 010-7730"),
    "meridian": ("Meridian Molecular Diagnostics", "15 Genome Way, Lakeview  |  CAP 0000000 (fictional)"),
    "cedar": ("Cedar Hollow Imaging", "302 Elm Street, Springfield  |  Tel (555) 010-2290"),
    "bluefield": ("Bluefield Health Plan", "PO Box 4411, Capital City  |  Provider services (555) 010-9000"),
}

LAB_HEAD = ["Test", "Result", "Flag", "Units", "Reference range"]

# Body blocks: ("h", heading) ("p", text) ("table", rows; first row = header)
# ("kv", [(key, value)]) ("pb",) page break ("sig", signature line)
DOCS = [
    {
        "file": "01_lab_cbc_cmp.pdf", "fmt": "pdf", "patient": "P1", "facility": "northgate",
        "title": "Laboratory Report",
        "meta": [("Collected", "2026-10-02 07:45"), ("Reported", "2026-10-02 14:10"),
                 ("Ordering physician", "Elena Varga, MD"), ("Specimen", "Venous blood")],
        "body": [
            ("h", "Complete Blood Count"),
            ("table", [LAB_HEAD,
                       ["WBC", "4.1", "", "x10^9/L", "4.0 - 11.0"],
                       ["Hemoglobin", "9.8", "L", "g/dL", "12.0 - 16.0"],
                       ["Hematocrit", "29.6", "L", "%", "36.0 - 46.0"],
                       ["Platelets", "142", "L", "x10^9/L", "150 - 400"],
                       ["Absolute neutrophils", "2.3", "", "x10^9/L", "1.8 - 7.7"],
                       ["Absolute lymphocytes", "1.2", "", "x10^9/L", "1.0 - 4.8"]]),
            ("h", "Comprehensive Metabolic Panel"),
            ("table", [LAB_HEAD,
                       ["Sodium", "138", "", "mmol/L", "135 - 145"],
                       ["Potassium", "4.4", "", "mmol/L", "3.5 - 5.1"],
                       ["BUN", "28", "H", "mg/dL", "7 - 20"],
                       ["Creatinine", "1.6", "H", "mg/dL", "0.6 - 1.1"],
                       ["eGFR", "35", "L", "mL/min/1.73m2", "> 60"],
                       ["Calcium", "10.9", "H", "mg/dL", "8.5 - 10.2"],
                       ["Total protein", "8.9", "H", "g/dL", "6.0 - 8.3"],
                       ["Albumin", "3.2", "L", "g/dL", "3.5 - 5.0"],
                       ["ALT", "22", "", "U/L", "7 - 35"]]),
            ("h", "Additional Tests"),
            ("table", [LAB_HEAD,
                       ["LDH", "245", "", "U/L", "140 - 280"],
                       ["Beta-2 microglobulin", "4.2", "H", "mg/L", "0.8 - 2.2"]]),
            ("p", "Comment: Hypercalcemia and reduced renal function. Critical-adjacent calcium phoned to "
                  "Dr. Varga's office on 2026-10-02 at 14:20 (read-back confirmed)."),
            ("sig", "Electronically verified by K. Morales, MLS(ASCP)"),
        ],
        "expected_types": ["lab_results"],
        "key_facts": ["Hemoglobin 9.8 g/dL (L)", "Creatinine 1.6 mg/dL (H)", "Calcium 10.9 mg/dL (H)",
                      "Albumin 3.2 g/dL (L)", "Beta-2 microglobulin 4.2 mg/L (H)", "all dated 2026-10-02"],
        "tests": "Text-layer PDF -> pdf_text geometry; tabular labs with flags and ranges.",
    },
    {
        "file": "02_lab_spep_flc_scan.png", "fmt": "png", "patient": "P1", "facility": "northgate",
        "title": "Protein Electrophoresis and Free Light Chains",
        "meta": [("Collected", "2026-10-02 07:45"), ("Reported", "2026-10-05 11:30"),
                 ("Ordering physician", "Elena Varga, MD")],
        "body": [
            ("h", "Serum Protein Electrophoresis (SPEP)"),
            ("table", [LAB_HEAD,
                       ["Total protein", "8.9", "H", "g/dL", "6.0 - 8.3"],
                       ["Albumin", "3.1", "L", "g/dL", "3.5 - 5.0"],
                       ["Alpha-1 globulin", "0.3", "", "g/dL", "0.1 - 0.4"],
                       ["Alpha-2 globulin", "0.8", "", "g/dL", "0.5 - 1.0"],
                       ["Beta globulin", "0.9", "", "g/dL", "0.6 - 1.2"],
                       ["Gamma globulin", "3.8", "H", "g/dL", "0.7 - 1.6"],
                       ["M-spike", "2.8", "H", "g/dL", "not detected"]]),
            ("p", "Immunofixation: a monoclonal IgG kappa band is identified in the gamma region."),
            ("h", "Serum Free Light Chains"),
            ("table", [LAB_HEAD,
                       ["Kappa free light chain", "312.0", "H", "mg/L", "3.3 - 19.4"],
                       ["Lambda free light chain", "9.8", "", "mg/L", "5.7 - 26.3"],
                       ["Kappa/lambda ratio", "31.84", "H", "ratio", "0.26 - 1.65"]]),
            ("h", "Quantitative Immunoglobulins"),
            ("table", [LAB_HEAD,
                       ["IgG", "3450", "H", "mg/dL", "700 - 1600"],
                       ["IgA", "42", "L", "mg/dL", "70 - 400"],
                       ["IgM", "18", "L", "mg/dL", "40 - 230"]]),
            ("sig", "Interpreted by Priya Raman, MD"),
        ],
        "expected_types": ["lab_results"],
        "key_facts": ["M-spike 2.8 g/dL", "IgG kappa monoclonal band", "Kappa FLC 312.0 mg/L",
                      "Lambda FLC 9.8 mg/L", "K/L ratio 31.84", "IgG 3450 mg/dL", "dated 2026-10-02"],
        "tests": "PNG scan (no text layer) -> Tesseract OCR; myeloma protein studies.",
    },
    {
        "file": "03_lab_tumor_marker_trend.xlsx", "fmt": "xlsx", "patient": "P2", "facility": "northgate",
        "title": "Cumulative Laboratory Results",
        "meta": [("Date range", "2026-04-10 to 2026-10-16"), ("Ordering physician", "Thomas Reed, MD")],
        "body": [
            ("h", "Tumor markers"),
            ("table", [["Collected", "Test", "Result", "Units", "Reference range", "Flag"],
                       ["2026-04-10", "CA 15-3", "38", "U/mL", "< 31", "H"],
                       ["2026-04-10", "CEA", "3.1", "ng/mL", "< 3.0", "H"],
                       ["2026-06-12", "CA 15-3", "44", "U/mL", "< 31", "H"],
                       ["2026-06-12", "CEA", "3.4", "ng/mL", "< 3.0", "H"],
                       ["2026-08-14", "CA 15-3", "52", "U/mL", "< 31", "H"],
                       ["2026-08-14", "CEA", "4.2", "ng/mL", "< 3.0", "H"],
                       ["2026-10-16", "CA 15-3", "61", "U/mL", "< 31", "H"],
                       ["2026-10-16", "CEA", "5.0", "ng/mL", "< 3.0", "H"]]),
            ("h", "Hematology"),
            ("table", [["Collected", "Test", "Result", "Units", "Reference range", "Flag"],
                       ["2026-10-16", "WBC", "3.2", "x10^9/L", "4.0 - 11.0", "L"],
                       ["2026-10-16", "Absolute neutrophils", "1.4", "x10^9/L", "1.8 - 7.7", "L"],
                       ["2026-10-16", "Hemoglobin", "11.6", "g/dL", "12.0 - 16.0", "L"],
                       ["2026-10-16", "Platelets", "168", "x10^9/L", "150 - 400", ""]]),
        ],
        "expected_types": ["lab_results"],
        "key_facts": ["CA 15-3 at 4 dates: 38, 44, 52, 61 U/mL", "CEA at 4 dates: 3.1, 3.4, 4.2, 5.0 ng/mL",
                      "WBC 3.2, ANC 1.4, Hgb 11.6, Plt 168 on 2026-10-16"],
        "tests": "XLSX parse; a dated series (one fact per date, not one per test).",
    },
    {
        "file": "04_fish_myeloma_panel.pdf", "fmt": "pdf", "patient": "P1", "facility": "lakeshore",
        "title": "Plasma Cell FISH Panel",
        "meta": [("Accession", "SYN-FC26-0418"), ("Specimen", "Bone marrow aspirate, CD138-enriched plasma cells"),
                 ("Collected", "2026-09-18"), ("Reported", "2026-09-25"), ("Referring physician", "Elena Varga, MD")],
        "body": [
            ("h", "Results (200 nuclei scored per probe)"),
            ("table", [["Probe", "Target", "Result", "% abnormal nuclei", "Normal cutoff"],
                       ["IGH/FGFR3 dual fusion", "t(4;14)", "DETECTED", "38%", "1.5%"],
                       ["IGH/CCND1 dual fusion", "t(11;14)", "Not detected", "0.5%", "1.5%"],
                       ["IGH/MAF dual fusion", "t(14;16)", "Not detected", "0%", "1.5%"],
                       ["TP53/CEP17", "del(17p)", "Not detected", "2%", "7%"],
                       ["CDKN2C/CKS1B", "1p32 deletion / 1q21 gain", "1q21 gain DETECTED (3 copies)", "52%", "6%"],
                       ["D13S319/LAMP1", "del(13q) / monosomy 13", "DETECTED (monosomy 13)", "61%", "5%"]]),
            ("p", "ISCN: nuc ish(FGFR3,IGH)x3(FGFR3 con IGHx2)[76/200],(CKS1Bx3)[104/200],"
                  "(D13S319,LAMP1)x1[122/200]"),
            ("h", "Interpretation"),
            ("p", "ABNORMAL. Plasma cells carry t(4;14) (FGFR3/IGH), gain of 1q21 and monosomy 13. "
                  "No del(17p), t(11;14) or t(14;16). t(4;14) with 1q21 gain is a high-risk cytogenetic profile."),
            ("sig", "Reviewed by Lena Fischer, PhD, FACMG (fictional)"),
        ],
        "expected_types": ["fish"],
        "key_facts": ["t(4;14) detected 38%", "1q21 gain detected 52%", "monosomy 13 detected 61%",
                      "del(17p) not detected", "t(11;14) not detected", "t(14;16) not detected", "collected 2026-09-18"],
        "tests": "Text-layer PDF; positive and negative findings both matter.",
    },
    {
        "file": "05_karyotype_cll.docx", "fmt": "docx", "patient": "P3", "facility": "lakeshore",
        "title": "Chromosome Analysis (Karyotype)",
        "meta": [("Accession", "SYN-CG26-0233"), ("Specimen", "Peripheral blood, CpG-stimulated 72-hour culture"),
                 ("Collected", "2026-07-11"), ("Reported", "2026-07-30"), ("Referring physician", "Aisha Bello, MD")],
        "body": [
            ("h", "Result"),
            ("kv", [("Karyotype", "45,XY,del(11)(q22q23),-17[6]/46,XY[14]"),
                    ("Metaphases analyzed", "20"), ("Band level", "400"), ("Abnormal metaphases", "6 of 20")]),
            ("h", "Interpretation"),
            ("p", "ABNORMAL MALE KARYOTYPE. Six of twenty metaphases show a deletion of the long arm of chromosome 11 "
                  "(11q22q23, including the ATM region) and loss of one chromosome 17 (including TP53). The remaining "
                  "metaphases are normal. With two abnormalities this does not meet the definition of a complex "
                  "karyotype (three or more). Confirmation of 17p loss by FISH is recommended."),
            ("sig", "Lena Fischer, PhD, FACMG (fictional)"),
        ],
        "expected_types": ["cytogenetics"],
        "key_facts": ["karyotype 45,XY,del(11)(q22q23),-17[6]/46,XY[14]", "6/20 abnormal metaphases",
                      "not complex karyotype", "collected 2026-07-11"],
        "tests": "DOCX parse; ISCN notation must survive verbatim.",
    },
    {
        "file": "06_ngs_breast_panel.pdf", "fmt": "pdf", "patient": "P2", "facility": "meridian",
        "title": "Comprehensive Genomic Profiling - Solid Tumor (324 genes, DNA)",
        "meta": [("Specimen", "Liver core biopsy (metastatic breast carcinoma), tumor content 60%"),
                 ("Collected", "2026-08-20"), ("Reported", "2026-09-03"), ("Ordering physician", "Thomas Reed, MD")],
        "body": [
            ("h", "Clinically significant variants"),
            ("table", [["Gene", "Transcript", "cDNA", "Protein", "VAF", "Classification"],
                       ["PIK3CA", "NM_006218.4", "c.3140A>G", "p.His1047Arg (H1047R)", "31.2%", "Tier I"],
                       ["ESR1", "NM_000125.4", "c.1610A>C", "p.Tyr537Ser (Y537S)", "4.8%", "Tier I"],
                       ["TP53", "NM_000546.6", "c.818G>A", "p.Arg273His (R273H)", "22.0%", "Tier II"]]),
            ("h", "Variants of uncertain significance"),
            ("table", [["Gene", "Transcript", "cDNA", "Protein", "VAF", "Classification"],
                       ["ARID1A", "NM_006015.6", "c.4625G>A", "p.Gly1542Asp", "12.4%", "VUS"]]),
            ("h", "Genomic signatures and copy number"),
            ("kv", [("Tumor mutational burden", "4.1 mut/Mb (low)"), ("Microsatellite status", "MS-stable"),
                    ("ERBB2 (HER2) copy number", "2.1 - not amplified"),
                    ("BRCA1 / BRCA2", "No pathogenic variants detected")]),
            ("h", "Interpretation"),
            ("p", "PIK3CA H1047R and the ESR1 Y537S ligand-binding-domain mutation are relevant to endocrine "
                  "therapy selection in HR-positive metastatic breast cancer. The low ESR1 allele fraction suggests "
                  "a subclonal, therapy-acquired variant."),
            ("sig", "Signed out by Daniel Osei, MD, PhD (fictional)"),
        ],
        "expected_types": ["ngs"],
        "key_facts": ["PIK3CA c.3140A>G p.H1047R VAF 31.2%", "ESR1 c.1610A>C p.Y537S VAF 4.8%",
                      "TP53 c.818G>A p.R273H VAF 22.0%", "ARID1A VUS", "TMB 4.1 mut/Mb", "MSS", "ERBB2 not amplified"],
        "tests": "genomic_variant extraction from a text-layer PDF (HGVS, VAF, tier).",
    },
    {
        "file": "07_ngs_cll_ighv_scan.pdf", "fmt": "scan-pdf", "patient": "P3", "facility": "meridian",
        "title": "CLL Prognostic Molecular Panel",
        "meta": [("Specimen", "Peripheral blood"), ("Collected", "2026-07-11"), ("Reported", "2026-07-24"),
                 ("Ordering physician", "Aisha Bello, MD")],
        "body": [
            ("h", "IGHV somatic hypermutation analysis"),
            ("kv", [("Productive rearrangement", "IGHV1-69*01 / IGHD3-3 / IGHJ6"),
                    ("Identity to germline", "98.9%"),
                    ("IGHV status", "UNMUTATED (identity 98% or higher)")]),
            ("h", "Targeted sequencing (TP53, NOTCH1, SF3B1, ATM, BIRC3, BTK, PLCG2)"),
            ("table", [["Gene", "cDNA", "Protein", "VAF", "Classification"],
                       ["TP53", "c.743G>A", "p.Arg248Gln (R248Q)", "18.0%", "Pathogenic"],
                       ["NOTCH1", "c.7541_7542del", "p.Pro2514Argfs*4", "12.0%", "Pathogenic"],
                       ["SF3B1", "c.2098A>G", "p.Lys700Glu (K700E)", "9.0%", "Pathogenic"]]),
            ("p", "No variants detected in ATM, BIRC3, BTK or PLCG2 (no BTK-inhibitor resistance mutations)."),
            ("pb",),
            ("h", "Interpretation"),
            ("p", "Unmutated IGHV with a pathogenic TP53 mutation (18% VAF) defines high-risk CLL. NOTCH1 and SF3B1 "
                  "mutations are additional adverse markers. Correlate with the concurrent karyotype "
                  "(SYN-CG26-0233), which shows loss of chromosome 17."),
            ("h", "Methods"),
            ("p", "IGHV: RT-PCR and Sanger sequencing, IMGT/V-QUEST alignment. Panel: hybrid-capture NGS, "
                  "limit of detection 2% VAF, mean depth 1,450x."),
            ("sig", "Signed out by Daniel Osei, MD, PhD (fictional)"),
        ],
        "expected_types": ["ngs"],
        "key_facts": ["IGHV unmutated, 98.9% identity, IGHV1-69", "TP53 p.R248Q VAF 18.0%",
                      "NOTCH1 p.P2514Rfs*4 VAF 12.0%", "SF3B1 p.K700E VAF 9.0%", "collected 2026-07-11"],
        "tests": "Two-page scanned PDF (image only) -> Tesseract across pages; genomic variants.",
    },
    {
        "file": "08_gep_recurrence_score.pdf", "fmt": "pdf", "patient": "P2", "facility": "meridian",
        "title": "Breast Cancer 21-Gene Recurrence Score Assay",
        "meta": [("Specimen", "Left breast lumpectomy, block A3"), ("Collected", "2023-05-04"),
                 ("Reported", "2023-05-15"), ("Ordering physician", "Thomas Reed, MD")],
        "body": [
            ("h", "Result"),
            ("kv", [("Recurrence Score", "14"),
                    ("9-year distant recurrence risk (endocrine therapy alone)", "4%"),
                    ("Absolute chemotherapy benefit", "< 1%")]),
            ("h", "Single-gene reporting (RT-PCR units)"),
            ("table", [["Gene", "Score", "Result"],
                       ["ER", "9.8", "Positive (cutoff 6.5)"],
                       ["PR", "7.1", "Positive (cutoff 5.5)"],
                       ["HER2", "8.9", "Negative (cutoff 10.7)"]]),
            ("p", "A Recurrence Score of 14 in node-negative, HR-positive, HER2-negative early breast cancer "
                  "indicates low risk of distant recurrence."),
        ],
        "expected_types": ["gep"],
        "key_facts": ["Recurrence Score 14", "distant recurrence risk 4%", "ER 9.8 positive", "PR 7.1 positive",
                      "HER2 8.9 negative", "dated 2023-05-04 (historical)"],
        "tests": "Gene expression profiling; an older (2023) report - dates must not be shifted to today.",
    },
    {
        "file": "09_mrd_ngs_photo.jpg", "fmt": "photo", "patient": "P1", "facility": "meridian",
        "title": "Minimal Residual Disease (MRD) Assessment by NGS",
        "meta": [("Specimen", "Bone marrow aspirate, first pull"), ("Collected", "2026-11-15"),
                 ("Reported", "2026-11-24"), ("Timepoint", "Day +100 after autologous stem cell transplant")],
        "body": [
            ("h", "Result"),
            ("kv", [("MRD status", "MRD NEGATIVE"),
                    ("Residual clonal cells", "0 per 1,104,321 cells evaluated"),
                    ("Sensitivity achieved", "1 x 10^-6"),
                    ("Tracked sequences", "2 (IGH, IGK) from clone ID sample 2026-03-02")]),
            ("p", "No residual myeloma clonotypes detected at a sensitivity of one in one million nucleated cells. "
                  "Sustained MRD negativity should be confirmed on serial assessment."),
            ("sig", "Daniel Osei, MD, PhD (fictional)"),
        ],
        "expected_types": ["mrd"],
        "key_facts": ["MRD negative", "sensitivity 1e-6", "0 / 1,104,321 cells", "collected 2026-11-15"],
        "tests": "Phone-photo JPG (rotated, tinted, low contrast) -> OCR robustness.",
    },
    {
        "file": "10_flow_cytometry_cll.pdf", "fmt": "pdf", "patient": "P3", "facility": "lakeshore",
        "title": "Flow Cytometry Immunophenotyping",
        "meta": [("Accession", "SYN-FL26-0912"), ("Specimen", "Peripheral blood"), ("Collected", "2026-07-11"),
                 ("Reported", "2026-07-12"), ("Referring physician", "Aisha Bello, MD")],
        "body": [
            ("h", "Summary"),
            ("kv", [("WBC", "26.4 x10^9/L"), ("Lymphocytes", "23.3 x10^9/L"),
                    ("Clonal B cells", "78% of lymphocytes (absolute 18.2 x10^9/L)")]),
            ("h", "Markers on the abnormal B-cell population"),
            ("table", [["Marker", "Result"],
                       ["CD19", "Positive"], ["CD5", "Positive (co-expressed)"], ["CD23", "Positive"],
                       ["CD20", "Dim"], ["CD200", "Positive"], ["CD10", "Negative"], ["FMC7", "Negative"],
                       ["Surface light chain", "Dim kappa, restricted (kappa:lambda 15:1)"],
                       ["CD38", "Positive in 34% of clonal cells"], ["ZAP-70", "Positive in 28% of clonal cells"]]),
            ("h", "Interpretation"),
            ("p", "Monoclonal kappa-restricted B-cell population with a CLL immunophenotype (Matutes score 5/5), "
                  "consistent with chronic lymphocytic leukemia. CD38 and ZAP-70 positivity are adverse markers."),
            ("sig", "Priya Raman, MD"),
        ],
        "expected_types": ["cytometry"],
        "key_facts": ["clonal B cells 78% / 18.2 x10^9/L", "CD5+ CD19+ CD23+ CD200+", "kappa restricted",
                      "CD38 34%", "ZAP-70 28%", "collected 2026-07-11"],
        "tests": "Flow cytometry; marker table with qualitative results.",
    },
    {
        "file": "11_bone_marrow_biopsy_scan.pdf", "fmt": "scan-pdf", "patient": "P1", "facility": "lakeshore",
        "title": "Surgical Pathology Report - Bone Marrow",
        "meta": [("Accession", "SYN-BM26-0418"), ("Collected", "2026-09-18"), ("Reported", "2026-09-23"),
                 ("Specimens", "A: right posterior iliac crest aspirate; B: core biopsy")],
        "body": [
            ("h", "Final Diagnosis"),
            ("p", "Bone marrow, aspirate and core biopsy: PLASMA CELL MYELOMA, kappa light chain restricted, "
                  "45% plasma cells by CD138 immunohistochemistry on the core biopsy (32% on aspirate differential)."),
            ("h", "Aspirate differential (500 cells)"),
            ("table", [["Cell type", "%"], ["Blasts", "1"], ["Promyelocytes", "2"], ["Myelocytes", "6"],
                       ["Metamyelocytes", "5"], ["Bands / neutrophils", "22"], ["Eosinophils", "2"],
                       ["Lymphocytes", "10"], ["Monocytes", "2"], ["Erythroid precursors", "18"],
                       ["Plasma cells", "32"]]),
            ("pb",),
            ("h", "Core biopsy"),
            ("p", "Cellularity 70% (age-expected 30-40%). Sheets and interstitial clusters of plasma cells. "
                  "Trilineage hematopoiesis is decreased. Reticulin stain: MF-1. Congo red: negative for amyloid."),
            ("h", "Immunohistochemistry / in situ hybridization"),
            ("table", [["Stain", "Result"], ["CD138", "Positive, about 45% of cellularity"],
                       ["Kappa ISH", "Restricted"], ["Lambda ISH", "Rare cells"], ["CD56", "Positive"],
                       ["CD117", "Negative"], ["Cyclin D1", "Negative"]]),
            ("p", "Comment: Concurrent FISH (SYN-FC26-0418) reported separately."),
            ("sig", "Priya Raman, MD - electronically signed 2026-09-23"),
        ],
        "expected_types": ["bone_marrow"],
        "key_facts": ["plasma cells 45% (core, CD138)", "plasma cells 32% (aspirate)", "cellularity 70%",
                      "kappa restricted", "Congo red negative", "collected 2026-09-18"],
        "tests": "Two-page scanned PDF; IHC inside a bone-marrow report (should still be bone_marrow).",
    },
    {
        "file": "12_pet_ct_follicular.pdf", "fmt": "pdf", "patient": "P4", "facility": "cedar",
        "title": "PET-CT Skull Base to Mid-Thigh",
        "meta": [("Exam date", "2026-08-05"), ("Referring physician", "Elena Varga, MD"),
                 ("Radiologist", "Michael Chen, MD")],
        "body": [
            ("h", "Indication"), ("p", "Follicular lymphoma, initial staging."),
            ("h", "Technique"),
            ("p", "10.2 mCi F-18 FDG IV; blood glucose 96 mg/dL; uptake time 62 minutes. Low-dose CT for "
                  "attenuation correction and localization."),
            ("h", "Findings"),
            ("table", [["Site", "Size", "SUVmax"],
                       ["Left axillary node", "2.1 x 1.4 cm", "6.2"],
                       ["Retroperitoneal nodal conglomerate", "5.6 x 3.9 cm", "8.4"],
                       ["Left external iliac node", "4.2 x 3.1 cm", "9.8"],
                       ["Mesenteric nodes (largest)", "2.3 cm", "5.1"],
                       ["Spleen (diffuse)", "14.1 cm craniocaudal", "3.9"],
                       ["Liver (reference)", "-", "2.6"]]),
            ("p", "Neck: no hypermetabolic adenopathy. Bones: no focal marrow uptake."),
            ("h", "Impression"),
            ("p", "1. FDG-avid lymphadenopathy above and below the diaphragm with splenic involvement, "
                  "consistent with Lugano stage III disease. 2. Highest uptake in the left external iliac node "
                  "(SUVmax 9.8); no uptake pattern to suggest transformation."),
        ],
        "expected_types": ["imaging"],
        "key_facts": ["left external iliac node 4.2 x 3.1 cm SUVmax 9.8", "retroperitoneal 5.6 x 3.9 cm SUVmax 8.4",
                      "spleen 14.1 cm", "Lugano stage III", "exam 2026-08-05"],
        "tests": "Imaging measurements (size + SUV) on a text-layer PDF.",
    },
    {
        "file": "13_mammogram_report.txt", "fmt": "txt", "patient": "P2", "facility": "cedar",
        "title": "Bilateral Diagnostic Mammogram with Tomosynthesis",
        "meta": [("Exam date", "2026-05-20"), ("Radiologist", "Michael Chen, MD")],
        "body": [
            ("h", "History"), ("p", "Left breast cancer 2023, status post lumpectomy and radiation."),
            ("h", "Findings"),
            ("p", "Breast density: heterogeneously dense (BI-RADS density C). Postsurgical architectural distortion "
                  "in the left upper outer quadrant is stable compared with 2025-05-14. No suspicious mass, "
                  "calcifications or new distortion in either breast."),
            ("h", "Impression"),
            ("p", "BI-RADS 2: Benign. Recommend routine annual mammography."),
        ],
        "expected_types": ["imaging"],
        "key_facts": ["BI-RADS 2", "density C", "exam 2026-05-20"],
        "tests": "Plain-text upload (no geometry at all -> plain document view).",
    },
    {
        "file": "14_whole_body_ct_myeloma.md", "fmt": "md", "patient": "P1", "facility": "cedar",
        "title": "Low-Dose Whole-Body CT (Skeletal Survey)",
        "meta": [("Exam date", "2026-09-20"), ("Radiologist", "Michael Chen, MD")],
        "body": [
            ("h", "Indication"), ("p", "Newly diagnosed plasma cell myeloma; assess bone disease."),
            ("h", "Findings"),
            ("table", [["Site", "Finding", "Size"],
                       ["Skull, right parietal", "Lytic lesion", "1.2 cm"],
                       ["Left humerus, proximal shaft", "Lytic lesion, no cortical breach", "2.0 cm"],
                       ["T11 vertebral body", "Compression fracture, 30% height loss, no retropulsion", "-"],
                       ["Right 6th rib", "Lytic lesion with pathologic fracture", "1.5 cm"],
                       ["Pelvis", "Multiple subcentimeter lytic lesions", "< 1 cm"]]),
            ("h", "Impression"),
            ("p", "Diffuse lytic bone disease consistent with myeloma, including a T11 compression fracture and a "
                  "pathologic right 6th rib fracture."),
        ],
        "expected_types": ["imaging"],
        "key_facts": ["multiple lytic lesions", "T11 compression fracture 30%", "rib pathologic fracture",
                      "exam 2026-09-20"],
        "tests": "Markdown upload; findings table.",
    },
    {
        "file": "15_progress_note_mcl.docx", "fmt": "docx", "patient": "P5", "facility": "riverbend",
        "title": "Hematology/Oncology Progress Note",
        "meta": [("Visit date", "2026-10-21"), ("Provider", "Aisha Bello, MD"), ("Visit type", "Established patient")],
        "body": [
            ("h", "History of present illness"),
            ("p", "71-year-old man with mantle cell lymphoma diagnosed 2026-05-12, stage IV (marrow and "
                  "gastrointestinal involvement), Ki-67 40%, classic morphology, TP53 wild type, s-MIPI high risk. "
                  "Presents for cycle 4 day 1 of bendamustine-rituximab. Tolerating treatment; mild fatigue, no fevers, "
                  "night sweats resolved. Labs reviewed today and adequate for treatment."),
            ("h", "Current medications"),
            ("table", [["Medication", "Dose", "Route", "Frequency"],
                       ["Bendamustine", "90 mg/m2", "IV", "Days 1-2 every 28 days"],
                       ["Rituximab", "375 mg/m2", "IV", "Day 1 every 28 days"],
                       ["Acyclovir", "400 mg", "PO", "Twice daily"],
                       ["Ondansetron", "8 mg", "PO", "Every 8 hours as needed"],
                       ["Amlodipine", "5 mg", "PO", "Daily"]]),
            ("h", "Examination"),
            ("p", "BP 128/76, HR 78, temperature 36.8 C, weight 82.4 kg. ECOG performance status 1. No palpable "
                  "lymphadenopathy; spleen tip not palpable."),
            ("h", "Assessment and plan"),
            ("p", "1. Mantle cell lymphoma, stage IV (ICD-10 C83.10): clinical response. Proceed with cycle 4. "
                  "Interim PET-CT after cycle 4. Discuss rituximab maintenance after 6 cycles."),
            ("p", "2. Essential hypertension (ICD-10 I10): controlled on amlodipine."),
            ("p", "3. Infection prophylaxis: continue acyclovir; hepatitis B core antibody negative."),
            ("sig", "Aisha Bello, MD - signed 2026-10-21 16:05"),
        ],
        "expected_types": ["office_visit"],
        "key_facts": ["mantle cell lymphoma stage IV (C83.10)", "hypertension (I10)", "Ki-67 40%",
                      "bendamustine 90 mg/m2", "rituximab 375 mg/m2", "acyclovir 400 mg BID", "amlodipine 5 mg daily",
                      "ECOG 1", "weight 82.4 kg", "visit 2026-10-21"],
        "tests": "DOCX note; conditions + drugs + observations from one document.",
    },
    {
        "file": "16_office_visit_breast_with_labs.pdf", "fmt": "pdf", "patient": "P2", "facility": "riverbend",
        "title": "Breast Oncology Follow-up Visit",
        "meta": [("Visit date", "2026-10-16"), ("Provider", "Thomas Reed, MD")],
        "body": [
            ("h", "Interval history"),
            ("p", "Metastatic HR-positive, HER2-low breast cancer with liver metastases (first recurrence 2026-02). "
                  "On letrozole 2.5 mg daily plus palbociclib 125 mg days 1-21 every 28 days since 2026-03-02. "
                  "Restaging CT on 2026-10-09 shows two new liver lesions. CA 15-3 has risen from 38 to 61 U/mL. "
                  "Tumor NGS: PIK3CA H1047R and ESR1 Y537S."),
            ("h", "Laboratory results (collected 2026-10-16)"),
            ("table", [LAB_HEAD,
                       ["WBC", "3.2", "L", "x10^9/L", "4.0 - 11.0"],
                       ["Absolute neutrophils", "1.4", "L", "x10^9/L", "1.8 - 7.7"],
                       ["Hemoglobin", "11.6", "L", "g/dL", "12.0 - 16.0"],
                       ["Platelets", "168", "", "x10^9/L", "150 - 400"],
                       ["ALT", "48", "H", "U/L", "7 - 35"],
                       ["AST", "52", "H", "U/L", "8 - 33"],
                       ["Alkaline phosphatase", "168", "H", "U/L", "44 - 147"],
                       ["Total bilirubin", "0.9", "", "mg/dL", "0.1 - 1.2"],
                       ["Glucose", "104", "H", "mg/dL", "70 - 99"]]),
            ("h", "Assessment and plan"),
            ("p", "Progression on letrozole/palbociclib. Discontinue both. Start fulvestrant 500 mg IM on days 1 and 15 "
                  "of cycle 1, then every 28 days, with capivasertib 400 mg PO twice daily, 4 days on / 3 days off. "
                  "Baseline HbA1c before capivasertib. Return in 2 weeks with CBC and CMP."),
            ("sig", "Thomas Reed, MD"),
        ],
        "expected_types": ["office_visit", "lab_results"],
        "key_facts": ["progression on letrozole + palbociclib", "start fulvestrant 500 mg + capivasertib 400 mg",
                      "ALT 48, AST 52, ALP 168 (H)", "WBC 3.2, ANC 1.4", "visit/labs 2026-10-16"],
        "tests": "Multi-label (office_visit + lab_results); routes to more than one extractor.",
    },
    {
        "file": "17_ihc_breast_biomarkers.pdf", "fmt": "pdf", "patient": "P2", "facility": "lakeshore",
        "title": "Breast Biomarker Immunohistochemistry",
        "meta": [("Accession", "SYN-SP23-1187"), ("Specimen", "Left breast, 1 o'clock, ultrasound-guided core biopsy"),
                 ("Collected", "2023-03-28"), ("Reported", "2023-03-31")],
        "body": [
            ("h", "Diagnosis"),
            ("p", "Invasive ductal carcinoma, Nottingham grade 2 (tubules 3, nuclear pleomorphism 2, mitoses 1; "
                  "total 6/9)."),
            ("h", "Biomarker results"),
            ("table", [["Marker", "Clone", "Result", "Interpretation"],
                       ["Estrogen receptor (ER)", "SP1", "95% of cells, strong intensity (Allred 8)", "Positive"],
                       ["Progesterone receptor (PR)", "1E2", "40% of cells, moderate intensity (Allred 6)", "Positive"],
                       ["HER2", "4B5", "Score 1+", "Negative (HER2-low)"],
                       ["Ki-67", "30-9", "22%", "Intermediate"]]),
            ("p", "Cold ischemia time under 1 hour; formalin fixation 8 hours. External and internal controls "
                  "show appropriate staining."),
            ("sig", "Priya Raman, MD"),
        ],
        "expected_types": ["immunohistochemistry"],
        "key_facts": ["ER 95% strong Allred 8 positive", "PR 40% Allred 6 positive", "HER2 1+ (HER2-low)",
                      "Ki-67 22%", "IDC grade 2", "collected 2023-03-28"],
        "tests": "IHC (CDEW-only type -> promop OTHER).",
    },
    {
        "file": "18_consent_chemoimmunotherapy.pdf", "fmt": "pdf", "patient": "P4", "facility": "riverbend",
        "title": "Informed Consent for Chemoimmunotherapy",
        "meta": [("Date", "2026-08-19"), ("Physician", "Elena Varga, MD")],
        "body": [
            ("h", "Proposed treatment"),
            ("p", "Bendamustine and obinutuzumab for follicular lymphoma: six 28-day cycles, followed by obinutuzumab "
                  "maintenance every 2 months for up to 2 years if there is a response."),
            ("h", "Risks discussed"),
            ("p", "Low blood counts and infection; infusion reactions; nausea and fatigue; reactivation of hepatitis B; "
                  "skin rash; tumor lysis syndrome; rare serious infections including progressive multifocal "
                  "leukoencephalopathy; possible secondary cancers."),
            ("h", "Alternatives discussed"),
            ("p", "Observation (watch and wait), rituximab alone, other chemoimmunotherapy regimens, clinical trials."),
            ("p", "I have had the opportunity to ask questions and all were answered. I consent to the treatment "
                  "described above. I understand I may withdraw consent at any time."),
            ("kv", [("Patient signature", "/s/ Samuel Ortega        Date: 2026-08-19"),
                    ("Physician signature", "/s/ Elena Varga, MD     Date: 2026-08-19"),
                    ("Witness", "/s/ Grace Liu, RN          Date: 2026-08-19"),
                    ("Interpreter", "Not required")]),
        ],
        "expected_types": ["consent"],
        "key_facts": ["consent for bendamustine + obinutuzumab", "signed 2026-08-19"],
        "tests": "Consent form; should classify but yield few or no extractable facts.",
    },
    {
        "file": "19_health_care_proxy_scan.png", "fmt": "png", "patient": "P5", "facility": "riverbend",
        "title": "Health Care Proxy",
        "meta": [("Date signed", "2026-06-02")],
        "body": [
            ("p", "I, Henry Baptiste, hereby appoint Claire Baptiste (spouse), telephone (555) 010-2271, as my health "
                  "care agent to make any and all health care decisions for me, except to the extent that I state "
                  "otherwise. This proxy takes effect only when I am determined to be unable to make my own health "
                  "care decisions."),
            ("p", "Alternate agent: if the person I appoint is unable, unwilling or unavailable, I appoint Marc "
                  "Baptiste (son), telephone (555) 010-3318."),
            ("h", "Instructions and limitations"),
            ("p", "If I have a terminal condition with no reasonable expectation of recovery, I do not want "
                  "cardiopulmonary resuscitation or mechanical ventilation. I do want comfort care and pain relief."),
            ("kv", [("Signature", "/s/ Henry Baptiste    Date: 2026-06-02"),
                    ("Witness 1", "/s/ Jorge Alvarez"), ("Witness 2", "/s/ Rebecca Kim")]),
        ],
        "expected_types": ["advance_directive"],
        "key_facts": ["agent Claire Baptiste", "alternate Marc Baptiste", "no CPR / ventilation if terminal",
                      "signed 2026-06-02"],
        "tests": "Scanned PNG advance directive.",
    },
    {
        "file": "20_medical_records_bundle.pdf", "fmt": "pdf", "patient": "P4", "facility": "riverbend",
        "title": "Medical Records - Chart Export",
        "meta": [("Date range", "2025-11-14 to 2026-07-30"), ("Prepared", "2026-08-01"),
                 ("Purpose", "Continuity of care / second opinion")],
        "body": [
            ("h", "Contents"),
            ("table", [["#", "Document", "Date"],
                       ["1", "Emergency department visit", "2025-11-14"],
                       ["2", "Surgical pathology - excisional lymph node biopsy", "2025-12-03"],
                       ["3", "Hematology consultation", "2026-01-08"],
                       ["4", "Laboratory results", "2026-07-30"],
                       ["5", "Medications and allergies", "2026-07-30"]]),
            ("pb",),
            ("h", "1. Emergency department visit - 2025-11-14"),
            ("p", "62-year-old man with three weeks of left lower abdominal discomfort. CT abdomen/pelvis with contrast: "
                  "retroperitoneal and left iliac lymphadenopathy up to 4.5 cm, mild splenomegaly. Discharged with "
                  "outpatient referral for biopsy."),
            ("pb",),
            ("h", "2. Surgical pathology - 2025-12-03"),
            ("p", "Left inguinal lymph node, excision: FOLLICULAR LYMPHOMA, grade 1-2 of 3 (low grade), follicular "
                  "pattern greater than 75%."),
            ("table", [["Stain", "Result"], ["CD20", "Positive"], ["CD10", "Positive"], ["BCL2", "Positive"],
                       ["BCL6", "Positive"], ["Ki-67", "15%"], ["Cyclin D1", "Negative"]]),
            ("pb",),
            ("h", "3. Hematology consultation - 2026-01-08"),
            ("p", "Follicular lymphoma, grade 1-2, stage III. FLIPI 3 (high risk): age over 60, stage III-IV, more than "
                  "4 nodal areas. LDH normal, hemoglobin 12.6 g/dL. No GELF criteria met; plan watch and wait with "
                  "imaging in 6 months."),
            ("pb",),
            ("h", "4. Laboratory results - collected 2026-07-30"),
            ("table", [LAB_HEAD,
                       ["WBC", "5.6", "", "x10^9/L", "4.0 - 11.0"],
                       ["Hemoglobin", "12.1", "L", "g/dL", "13.5 - 17.5"],
                       ["Platelets", "210", "", "x10^9/L", "150 - 400"],
                       ["LDH", "312", "H", "U/L", "140 - 280"],
                       ["Beta-2 microglobulin", "3.4", "H", "mg/L", "0.8 - 2.2"]]),
            ("h", "5. Medications and allergies"),
            ("table", [["Medication", "Dose", "Frequency"],
                       ["Lisinopril", "10 mg PO", "Daily"], ["Atorvastatin", "20 mg PO", "Nightly"]]),
            ("p", "Allergies: penicillin (rash)."),
        ],
        "expected_types": ["full_medical_records"],
        "key_facts": ["follicular lymphoma grade 1-2 (2025-12-03)", "CD20+ CD10+ BCL2+ BCL6+, Ki-67 15%",
                      "FLIPI 3 (2026-01-08)", "LDH 312 U/L and B2M 3.4 mg/L (2026-07-30)",
                      "lisinopril 10 mg, atorvastatin 20 mg", "penicillin allergy"],
        "tests": "Five-page bundle spanning many encounters and dates (pathology, labs, notes, meds).",
    },
    {
        "file": "21_insurance_prior_auth_letter.md", "fmt": "md", "patient": "P2", "facility": "bluefield",
        "title": "Prior Authorization Determination", "patient_block": False,
        "meta": [("Member", "Diane Okafor"), ("Member ID", "BHP-55210934 (fictional)"), ("Letter date", "2026-10-22"),
                 ("Authorization number", "PA-2026-881402"), ("Requesting provider", "Thomas Reed, MD")],
        "body": [
            ("p", "Dear Ms. Okafor,"),
            ("p", "We have reviewed the request from your provider for fulvestrant injection and capivasertib tablets. "
                  "The request is APPROVED for the period 2026-10-22 through 2027-04-21."),
            ("p", "This approval is not a guarantee of payment. Benefits depend on your eligibility on the date of "
                  "service and the terms of your plan. If you have questions, call Member Services at the number on "
                  "your ID card."),
            ("p", "Sincerely, Utilization Management Department"),
        ],
        "expected_types": [],
        "key_facts": ["(administrative letter - no clinical facts expected)"],
        "tests": "Not a clinical document type -> should route to the human-classification queue.",
    },
    {
        "file": "22_cbc_ldh_photo.jpg", "fmt": "photo", "patient": "P5", "facility": "northgate",
        "title": "Laboratory Report",
        "meta": [("Collected", "2026-10-21 08:10"), ("Reported", "2026-10-21 10:02"),
                 ("Ordering physician", "Aisha Bello, MD")],
        "body": [
            ("h", "CBC with differential"),
            ("table", [LAB_HEAD,
                       ["WBC", "3.9", "L", "x10^9/L", "4.0 - 11.0"],
                       ["Absolute neutrophils", "2.0", "", "x10^9/L", "1.8 - 7.7"],
                       ["Absolute lymphocytes", "0.9", "L", "x10^9/L", "1.0 - 4.8"],
                       ["Hemoglobin", "11.8", "L", "g/dL", "13.5 - 17.5"],
                       ["Platelets", "131", "L", "x10^9/L", "150 - 400"]]),
            ("h", "Chemistry"),
            ("table", [LAB_HEAD, ["LDH", "198", "", "U/L", "140 - 280"]]),
            ("sig", "Verified by T. Nguyen, MLS(ASCP)"),
        ],
        "expected_types": ["lab_results"],
        "key_facts": ["WBC 3.9 (L)", "ALC 0.9 (L)", "Hgb 11.8 (L)", "Plt 131 (L)", "LDH 198", "dated 2026-10-21"],
        "tests": "Phone-photo JPG of a lab sheet -> OCR + geometry on a skewed image.",
    },
    # ── Hormone / metabolic panels modelled on the vendor sample reports (ZRT,
    # SpectraCell, DUTCH). Each has a scanned twin with identical content, so
    # one Expected gold scores both and the metrics show what OCR costs.
    {
        "file": "23_serum_hormones_thyroid.pdf", "fmt": "pdf", "twin_scan": True, "patient": "P2",
        "facility": "northgate", "title": "Serum Hormone and Thyroid Panel",
        "meta": [("Collected", "2026-09-15 08:05"), ("Received", "2026-09-16"), ("Reported", "2026-09-18"),
                 ("Ordering physician", "Thomas Reed, MD"), ("Menopausal status", "Postmenopausal")],
        "body": [
            ("h", "Serum steroids and peptides"),
            ("plain", [["Test", "Result", "Flag", "Range", "Units"],
                       ["Estradiol", "< 5", "", "< 32", "pg/mL (postmenopausal)"],
                       ["Progesterone", "0.3", "", "0.1 - 0.8", "ng/mL (postmenopausal)"],
                       ["Testosterone, total", "22", "", "8 - 48", "ng/dL"],
                       ["SHBG", "64", "", "17 - 125", "nmol/L"],
                       ["DHEA-S", "61", "", "35 - 256", "µg/dL"],
                       ["Cortisol (morning)", "14.1", "", "6.2 - 19.4", "µg/dL"],
                       ["LH", "31.5", "", "15.9 - 54.0", "mIU/mL (postmenopausal)"],
                       ["FSH", "72.4", "", "23.0 - 116.3", "mIU/mL (postmenopausal)"]]),
            ("h", "Serum thyroid"),
            ("plain", [["Test", "Result", "Flag", "Range", "Units"],
                       ["TSH", "4.9", "H", "0.5 - 3.0", "µIU/mL"],
                       ["Free T4", "0.9", "", "0.7 - 2.5", "ng/dL"],
                       ["Free T3", "2.6", "", "2.4 - 4.2", "pg/mL"],
                       ["TPO antibodies", "184", "H", "< 70", "IU/mL"]]),
            ("h", "Other"),
            ("plain", [["Test", "Result", "Flag", "Range", "Units"],
                       ["Ferritin", "88", "", "16 - 145", "ng/mL"],
                       ["Vitamin D, 25-hydroxy", "22", "L", "30 - 100", "ng/mL"]]),
            ("kv", [("Therapies", "Letrozole 2.5 mg oral daily; palbociclib 125 mg oral days 1-21")]),
            ("h", "Lab comments"),
            ("p", "Estradiol is suppressed, as expected on aromatase inhibitor therapy. Raised TSH with positive TPO "
                  "antibodies suggests autoimmune (Hashimoto) thyroiditis; repeat thyroid testing in 6-8 weeks. "
                  "Vitamin D insufficiency."),
            ("sig", "Priya Raman, MD, Laboratory Director"),
        ],
        "expected_types": ["lab_results"],
        "key_facts": ["Estradiol < 5 pg/mL", "TSH 4.9 (H)", "Free T4 0.9", "TPO antibodies 184 (H)",
                      "FSH 72.4", "Vitamin D 22 (L)", "all dated 2026-09-15"],
        "tests": "Borderless, vendor-style results table; '< 5' censored value; therapies line.",
    },
    {
        "file": "24_male_hormone_panel.pdf", "fmt": "pdf", "twin_scan": True, "patient": "P5",
        "facility": "northgate", "title": "Hormone Balance Report - Male",
        "meta": [("Collected", "2026-09-30 07:50"), ("Received", "2026-10-01"), ("Reported", "2026-10-03"),
                 ("Ordering physician", "Aisha Bello, MD")],
        "body": [
            ("h", "Results"),
            ("plain", [["Test", "Result", "Flag", "Reference range", "Units"],
                       ["Estrone (E1)", "41", "H", "9 - 36", "pg/mL"],
                       ["Estradiol (E2)", "22", "", "< 40", "pg/mL"],
                       ["Luteinizing hormone (LH)", "9.8", "H", "1.7 - 8.6", "mIU/mL"],
                       ["Follicle stimulating hormone (FSH)", "14.2", "H", "1.5 - 12.4", "mIU/mL"],
                       ["Prolactin", "11.2", "", "4.0 - 15.2", "ng/mL"],
                       ["Testosterone, total", "248", "L", "264 - 916", "ng/dL"],
                       ["Testosterone, free (calculated)", "3.9", "L", "4.6 - 22.4", "ng/dL"],
                       ["SHBG", "61", "H", "16.5 - 55.9", "nmol/L"],
                       ["Androstenedione", "0.5", "L", "0.6 - 3.1", "ng/mL"],
                       ["DHEA-S", "74", "", "16 - 195", "µg/dL"],
                       ["IGF-1", "96", "", "55 - 166", "ng/mL"],
                       ["PSA, total", "1.8", "", "<= 4.0", "ng/mL"]]),
            ("h", "Lab comments"),
            ("p", "Low total and calculated free testosterone with raised LH and FSH, consistent with primary "
                  "hypogonadism; recent bendamustine may contribute. Confirm with a repeat early-morning testosterone."),
            ("sig", "Priya Raman, MD, Laboratory Director"),
        ],
        "expected_types": ["lab_results"],
        "key_facts": ["Testosterone total 248 ng/dL (L)", "free testosterone 3.9 ng/dL (L)", "LH 9.8 (H)",
                      "FSH 14.2 (H)", "SHBG 61 (H)", "PSA 1.8", "all dated 2026-09-30"],
        "tests": "Long hormone panel, borderless; '<=' and '<' ranges.",
    },
    {
        "file": "25_urine_hormones_cortisol_rhythm.pdf", "fmt": "pdf", "twin_scan": True, "patient": "P4",
        "facility": "northgate", "title": "Dried Urine Steroid Hormone Profile",
        "meta": [("Collected", "2026-06-10 (four timed samples)"), ("Reported", "2026-06-19"),
                 ("Ordering physician", "Elena Varga, MD")],
        "body": [
            ("h", "Daily free cortisol and cortisone pattern"),
            ("table", [["Test", "Sample", "Collected", "Result", "Flag", "Range", "Units"],
                       ["Free cortisol", "A - Waking", "2026-06-10 06:10", "18", "", "10 - 50", "ng/mg"],
                       ["Free cortisol", "B - Morning", "2026-06-10 07:00", "64", "", "30 - 130", "ng/mg"],
                       ["Free cortisol", "C - Afternoon", "2026-06-10 16:30", "21", "", "7 - 30", "ng/mg"],
                       ["Free cortisol", "D - Night", "2026-06-10 22:15", "4.1", "", "0 - 14", "ng/mg"],
                       ["Free cortisone", "A - Waking", "2026-06-10 06:10", "52", "", "40 - 120", "ng/mg"],
                       ["Free cortisone", "B - Morning", "2026-06-10 07:00", "148", "", "90 - 230", "ng/mg"],
                       ["Free cortisone", "C - Afternoon", "2026-06-10 16:30", "61", "", "32 - 111", "ng/mg"],
                       ["Free cortisone", "D - Night", "2026-06-10 22:15", "19", "", "0 - 55", "ng/mg"],
                       ["Melatonin (6-OHMS)", "A - Waking", "2026-06-10 06:10", "14.2", "", "10 - 85", "ng/mg"]]),
            ("pb",),
            ("h", "Hormone metabolites (pooled samples)"),
            ("table", [["Test", "Result", "Flag", "Range", "Units"],
                       ["Metabolized cortisol (THF + THE)", "4120", "", "2750 - 6500", "ng/mg"],
                       ["DHEA-S", "38", "", "30 - 1500", "ng/mg"],
                       ["Androsterone", "1310", "", "400 - 3000", "ng/mg"],
                       ["Etiocholanolone", "640", "", "400 - 1500", "ng/mg"],
                       ["Testosterone", "21", "L", "25 - 115", "ng/mg"],
                       ["5a-DHT", "8.4", "", "5 - 25", "ng/mg"],
                       ["Estrone (E1)", "3.9", "", "2.0 - 7.0", "ng/mg"],
                       ["Estradiol (E2)", "0.6", "", "0.2 - 0.7", "ng/mg"],
                       ["b-Pregnanediol", "145", "", "75 - 400", "ng/mg"]]),
            ("h", "Lab comments"),
            ("p", "Normal diurnal cortisol rhythm with a preserved morning rise. Urinary testosterone is low; correlate "
                  "with serum testosterone."),
            ("sig", "Priya Raman, MD, Laboratory Director"),
        ],
        "expected_types": ["lab_results"],
        "key_facts": ["free cortisol 18 / 64 / 21 / 4.1 ng/mg at 06:10, 07:00, 16:30, 22:15 on 2026-06-10",
                      "free cortisone x4 timepoints", "melatonin 14.2", "testosterone 21 ng/mg (L)"],
        "tests": "Same test at four times on one day - one fact per timepoint, not one per test.",
    },
    {
        "file": "26_metabolic_vitamin_panel.pdf", "fmt": "pdf", "twin_scan": True, "patient": "P3",
        "facility": "northgate", "title": "Metabolic, Lipid and Vitamin Panel",
        "meta": [("Collected", "2026-08-28 07:30 (fasting)"), ("Reported", "2026-08-29"),
                 ("Ordering physician", "Aisha Bello, MD")],
        "body": [
            ("h", "Lipids"),
            ("table", [LAB_HEAD,
                       ["Total cholesterol", "192", "", "mg/dL", "< 200"],
                       ["Triglycerides", "168", "H", "mg/dL", "< 150"],
                       ["HDL cholesterol", "38", "L", "mg/dL", "> 40"],
                       ["LDL cholesterol (calculated)", "120", "H", "mg/dL", "< 100"],
                       ["Non-HDL cholesterol", "154", "H", "mg/dL", "< 130"]]),
            ("h", "Glycemic markers"),
            ("table", [LAB_HEAD,
                       ["Glucose, fasting", "112", "H", "mg/dL", "70 - 99"],
                       ["Hemoglobin A1c", "6.1", "H", "%", "4.0 - 5.6"],
                       ["Insulin, fasting", "14.2", "", "µIU/mL", "2.6 - 24.9"],
                       ["HOMA-IR (calculated)", "3.9", "H", "index", "< 2.5"]]),
            ("h", "Inflammation and nutrition"),
            ("table", [LAB_HEAD,
                       ["hs-CRP", "3.4", "H", "mg/L", "< 3.0"],
                       ["Vitamin D, 25-hydroxy", "31", "", "ng/mL", "30 - 100"],
                       ["Vitamin B12", "412", "", "pg/mL", "232 - 1245"],
                       ["Folate, serum", "9.8", "", "ng/mL", "> 3.9"],
                       ["Ferritin", "245", "", "ng/mL", "24 - 336"],
                       ["Magnesium", "2.0", "", "mg/dL", "1.6 - 2.3"]]),
            ("p", "Comment: HbA1c and fasting glucose are in the prediabetes range."),
            ("sig", "Electronically verified by K. Morales, MLS(ASCP)"),
        ],
        "expected_types": ["lab_results"],
        "key_facts": ["HbA1c 6.1% (H)", "fasting glucose 112 (H)", "triglycerides 168 (H)", "HDL 38 (L)",
                      "LDL 120 (H)", "hs-CRP 3.4 (H)", "all dated 2026-08-28"],
        "tests": "Broad metabolic panel; '>' and '<' one-sided ranges; calculated values.",
    },
]

# Scans of the vendor sample reports in documents/ (public sample reports with
# placeholder patients), saved there as NN_vendor_*.pdf; each scan is the
# original's `_scan` twin. Skipped when the source file isn't present.
VENDOR = [
    {
        "src": "27_vendor_dutch_complete.pdf", "file": "27_vendor_dutch_complete_scan.pdf",
        "fmt": "scan-pdf", "expected_types": ["lab_results"],
        "key_facts": ["b-Pregnanediol 100.0 ng/mg", "Estradiol (E2) 4.00 ng/mg", "16-OH-E1 2.80 ng/mg",
                      "DHEA-S 16.0 ng/mg", "collected 2022-06-13 (4 timed samples)"],
        "tests": "11-page scan of a chart-heavy vendor report -> OCR on dense tables and graphs.",
    },
    {
        "src": "28_vendor_zrt_blood_profile.pdf", "file": "28_vendor_zrt_blood_profile_scan.pdf",
        "fmt": "scan-pdf", "expected_types": ["lab_results"],
        "key_facts": ["Estradiol 71 pg/mL", "Progesterone 12.0 ng/mL", "Testosterone < 10 (L)", "TSH < 0.2 (L)",
                      "Free T4 1.4", "collected 2018-07-28"],
        "tests": "5-page scan; results on page 1, age-range graphs after.",
    },
    {
        "src": "29_vendor_zrt_serum_advanced.pdf", "file": "29_vendor_zrt_serum_advanced_scan.pdf",
        "fmt": "scan-pdf", "expected_types": ["lab_results"],
        "key_facts": ["TSH 5 (H)", "TPOab 250 (H)", "FSH 15 (H)", "Ratio Pg/E2 42 (L)", "Ferritin 25",
                      "collected 2019-08-12"],
        "tests": "5-page scan; serum hormones, thyroid, ferritin.",
    },
    {
        "src": "30_vendor_spectracell_male_hormone.pdf", "file": "30_vendor_spectracell_male_hormone_scan.pdf",
        "fmt": "scan-pdf", "expected_types": ["lab_results"],
        "key_facts": ["Testosterone, total 379 ng/dL", "Estradiol 34 pg/mL", "DHEA-S 402 µg/dL", "IGF-1 82",
                      "PSA 0.5", "collected 2016-08-18"],
        "tests": "4-page scan; results interleaved with bar graphs and a SAMPLE watermark.",
    },
    {
        "src": "30_vendor_spectracell_male_hormone.pdf", "page": 1, "file": "31_vendor_spectracell_male_hormone_photo.jpg",
        "fmt": "photo", "expected_types": ["lab_results"],
        "key_facts": ["same results as 30 (page 2 only)"],
        "tests": "Phone photo of the results page: skew + watermark + bar graphs. Tesseract can't read this results "
                 "table even from the clean original (values sit in coloured bar-graph rows), so expect extraction "
                 "to rely on the model reading the image and geometry boxes to be missing.",
    },
]


# ── shared helpers ───────────────────────────────────────────────────────────

def header_pairs(doc):
    pairs = []
    if doc.get("patient_block", True):
        p = PATIENTS[doc["patient"]]
        pairs += [("Patient", p["name"]), ("DOB", p["dob"]), ("Sex", p["sex"]), ("MRN", p["mrn"])]
    return pairs + list(doc["meta"])


def text_table(rows):
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    fmt = lambda r: "  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip()  # noqa: E731
    return [fmt(rows[0]), "  ".join("-" * w for w in widths), *(fmt(r) for r in rows[1:])]


# ── renderers ────────────────────────────────────────────────────────────────

def build_pdf(doc) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=9.5, leading=12.5)
    cell = ParagraphStyle("c", parent=body, fontSize=8.5, leading=10.5)
    head = ParagraphStyle("h", parent=ss["Heading3"], fontSize=11, spaceBefore=8, spaceAfter=3)
    fac_name, fac_addr = FAC[doc["facility"]]
    width = letter[0] - 1.5 * inch

    def para(t, st=body):
        return Paragraph(escape(str(t)), st)

    def on_page(c, d):
        c.saveState()
        c.setFont("Helvetica", 7.5)
        c.setFillGray(0.35)
        c.drawString(0.75 * inch, 0.5 * inch, BANNER)
        c.drawRightString(letter[0] - 0.75 * inch, 0.5 * inch, f"Page {d.page}")
        c.restoreState()

    def kv_table(pairs, cols=2):
        cells = [[Paragraph(f"<b>{escape(k)}:</b> {escape(v)}", cell) for k, v in pairs[i:i + cols]]
                 for i in range(0, len(pairs), cols)]
        for r in cells:
            r += [""] * (cols - len(r))
        t = Table(cells, colWidths=[width / cols] * cols, hAlign="LEFT")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        return t

    story = [
        Paragraph(f"<b>{escape(fac_name)}</b>", ParagraphStyle("f", parent=body, fontSize=13, leading=16)),
        para(fac_addr, ParagraphStyle("a", parent=body, fontSize=8, textColor=colors.grey)),
        Spacer(1, 6),
        Paragraph(escape(doc["title"]), ParagraphStyle("t", parent=ss["Heading2"], spaceBefore=2, spaceAfter=6)),
        kv_table(header_pairs(doc)),
        Spacer(1, 6),
    ]
    for block in doc["body"]:
        kind = block[0]
        if kind == "h":
            story.append(para(block[1], head))
        elif kind == "p":
            story += [para(block[1]), Spacer(1, 4)]
        elif kind == "sig":
            story += [Spacer(1, 8), para(block[1], ParagraphStyle("s", parent=body, fontName="Helvetica-Oblique"))]
        elif kind == "kv":
            story += [kv_table(block[1], cols=1), Spacer(1, 4)]
        elif kind == "pb":
            story.append(PageBreak())
        elif kind in ("table", "plain"):
            rows = block[1]
            data = [[para(c, cell) for c in r] for r in rows]
            t = Table(data, colWidths=[width / len(rows[0])] * len(rows[0]), repeatRows=1, hAlign="LEFT")
            # "table": gridded; "plain": vendor style - no grid, a rule under the header only.
            t.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef1f4")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ] if kind == "table" else [
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ]))
            story += [t, Spacer(1, 6)]

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.75 * inch, rightMargin=0.75 * inch,
                      topMargin=0.7 * inch, bottomMargin=0.8 * inch, title=doc["title"],
                      author=fac_name).build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()


def rasterize(pdf_bytes, dpi):
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(pdf_bytes)
    return [pdf[i].render(scale=dpi / 72).to_pil() for i in range(len(pdf))]


def scanify(img, rng, photo=False):
    """Make a clean render look scanned (slight skew, noise, blur) or phone-photographed
    (larger skew, warm paper tint, lower contrast)."""
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    g = img.convert("L")
    angle = rng.uniform(2.0, 3.5) if photo else rng.uniform(0.4, 1.2)
    g = g.rotate(angle * rng.choice([-1, 1]), resample=Image.BICUBIC, expand=True,
                 fillcolor=150 if photo else 255)
    g = Image.blend(g, Image.effect_noise(g.size, 40), 0.07 if photo else 0.04)
    g = g.filter(ImageFilter.GaussianBlur(0.8 if photo else 0.4))
    if not photo:
        return g
    g = ImageEnhance.Contrast(g).enhance(0.8)
    return ImageOps.colorize(g, black="#262320", white="#efe7d4")


def write_pdf(doc, path, rng):
    path.write_bytes(build_pdf(doc))


def save_scan_pdf(pdf_bytes, path, rng):
    pages = [scanify(p, rng) for p in rasterize(pdf_bytes, dpi=150)]
    pages[0].save(path, "PDF", resolution=150, save_all=True, append_images=pages[1:])


def write_scan_pdf(doc, path, rng):
    save_scan_pdf(build_pdf(doc), path, rng)


def write_vendor(v, path, rng):
    src = (OUT / v["src"]).read_bytes()
    if v["fmt"] == "scan-pdf":
        save_scan_pdf(src, path, rng)
    else:  # photo of one page; vendor reports use small print, so photograph at phone-camera resolution
        img = scanify(rasterize(src, dpi=220)[v.get("page", 0)], rng, photo=True)
        img.convert("RGB").save(path, quality=72)


def write_image(doc, path, rng, photo=False):
    pages = rasterize(build_pdf(doc), dpi=150 if photo else 170)
    assert len(pages) == 1, f"{doc['file']} must fit one page for an image format"
    img = scanify(pages[0], rng, photo=photo)
    if path.suffix == ".jpg":
        img.convert("RGB").save(path, quality=72)
    else:
        img.save(path, optimize=True)


def write_docx(doc, path, rng):
    import docx
    from docx.shared import Pt

    d = docx.Document()
    d.styles["Normal"].font.size = Pt(10)
    fac_name, fac_addr = FAC[doc["facility"]]
    d.add_paragraph().add_run(fac_name).bold = True
    d.add_paragraph(fac_addr)
    d.add_heading(doc["title"], level=1)
    for k, v in header_pairs(doc):
        para = d.add_paragraph()
        para.add_run(f"{k}: ").bold = True
        para.add_run(v)
    for block in doc["body"]:
        kind = "table" if block[0] == "plain" else block[0]
        if kind == "h":
            d.add_heading(block[1], level=2)
        elif kind in ("p", "sig"):
            d.add_paragraph(block[1])
        elif kind == "kv":
            for k, v in block[1]:
                para = d.add_paragraph()
                para.add_run(f"{k}: ").bold = True
                para.add_run(v)
        elif kind == "pb":
            d.add_page_break()
        elif kind == "table":
            rows = block[1]
            t = d.add_table(rows=0, cols=len(rows[0]))
            t.style = "Table Grid"
            for i, r in enumerate(rows):
                cells = t.add_row().cells
                for c, v in zip(cells, r):
                    c.text = str(v)
                    if i == 0:
                        c.paragraphs[0].runs[0].bold = True
    d.sections[0].footer.paragraphs[0].text = BANNER
    d.core_properties.title = doc["title"]
    d.save(path)


def write_xlsx(doc, path, rng):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    bold = Font(bold=True)
    fac_name, _ = FAC[doc["facility"]]
    ws.append([fac_name])
    ws.append([doc["title"]])
    ws["A1"].font = ws["A2"].font = bold
    for k, v in header_pairs(doc):
        ws.append([k, v])
    for block in doc["body"]:
        if block[0] == "h":
            ws.append([])
            ws.append([block[1]])
            ws.cell(ws.max_row, 1).font = bold
        elif block[0] in ("table", "plain"):
            for i, r in enumerate(block[1]):
                ws.append([_num(c) if i else c for c in r])
                if i == 0:
                    for c in ws[ws.max_row]:
                        c.font = bold
        elif block[0] == "p":
            ws.append([block[1]])
    ws.append([])
    ws.append([BANNER])
    for col, w in zip("ABCDEF", (14, 24, 10, 10, 16, 6)):
        ws.column_dimensions[col].width = w
    wb.save(path)


def _num(v):
    try:
        return float(v) if "." in v else int(v)
    except (TypeError, ValueError):
        return v


def write_text(doc, path, rng, md=False):
    fac_name, fac_addr = FAC[doc["facility"]]
    out = []
    if md:
        out += [f"**{fac_name}**  ", fac_addr, "", f"# {doc['title']}", ""]
        out += [f"**{k}:** {v}  " for k, v in header_pairs(doc)] + [""]
    else:
        out += [fac_name, fac_addr, "", doc["title"].upper(), "=" * len(doc["title"]), ""]
        out += [f"{k}: {v}" for k, v in header_pairs(doc)] + [""]
    for block in doc["body"]:
        kind = "table" if block[0] == "plain" else block[0]
        if kind == "h":
            out += [f"## {block[1]}" if md else block[1].upper(), ""]
        elif kind in ("p", "sig"):
            out += [block[1], ""]
        elif kind == "kv":
            out += [f"- **{k}:** {v}" if md else f"{k}: {v}" for k, v in block[1]] + [""]
        elif kind == "table":
            rows = block[1]
            if md:
                out += ["| " + " | ".join(map(str, rows[0])) + " |", "|" + "---|" * len(rows[0])]
                out += ["| " + " | ".join(map(str, r)) + " |" for r in rows[1:]] + [""]
            else:
                out += text_table(rows) + [""]
    out += ["---" if md else "-" * 40, f"_{BANNER}_" if md else BANNER, ""]
    path.write_text("\n".join(out), encoding="utf-8")


WRITERS = {
    "pdf": write_pdf,
    "scan-pdf": write_scan_pdf,
    "png": write_image,
    "photo": lambda d, p, r: write_image(d, p, r, photo=True),
    "docx": write_docx,
    "xlsx": write_xlsx,
    "txt": write_text,
    "md": lambda d, p, r: write_text(d, p, r, md=True),
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261210)  # reproducible scans
    manifest = []

    def record(path, fmt, patient, doc, tests):
        manifest.append({
            "file": f"documents/{path.name}", "format": fmt, "bytes": path.stat().st_size, "patient": patient,
            "expected_types": doc["expected_types"], "key_facts": doc["key_facts"], "tests": tests,
        })
        print(f"{path.name:46} {fmt:9} {path.stat().st_size / 1024:7.1f} KB  {doc['expected_types']}")

    for doc in DOCS:
        path = OUT / doc["file"]
        WRITERS[doc["fmt"]](doc, path, rng)
        p = PATIENTS[doc["patient"]]
        patient = {"key": doc["patient"], "name": p["name"], "mrn": p["mrn"], "diagnosis": p["dx"]}
        record(path, doc["fmt"], patient, doc, doc["tests"])
        if doc.get("twin_scan"):
            twin = path.with_name(f"{path.stem}_scan.pdf")
            write_scan_pdf(doc, twin, rng)
            record(twin, "scan-pdf", patient, doc,
                   f"Scanned twin of {path.name} - same content and gold, so the metrics show the OCR cost.")

    for v in VENDOR:  # the originals as text-layer samples (one entry per source)
        src = OUT / v["src"]
        if src.exists() and v["fmt"] == "scan-pdf":
            record(src, "pdf", {"key": None, "name": "vendor sample (placeholder patient)"}, v,
                   f"Vendor original (text layer); compare with its scan {v['file']}.")
    for v in VENDOR:
        if not (OUT / v["src"]).exists():
            print(f"skip {v['file']}: {v['src']} not in documents/")
            continue
        path = OUT / v["file"]
        write_vendor(v, path, rng)
        record(path, v["fmt"], {"key": None, "name": "vendor sample (placeholder patient)", "source": v["src"]},
               v, v["tests"])
    (ROOT / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    print(f"\n{len(manifest)} documents -> {OUT}")


if __name__ == "__main__":
    main()
