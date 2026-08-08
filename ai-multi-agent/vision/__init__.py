"""Vision UI Navigation Agent core (challenge #7).

Library (framework-free) behind the vision node units. Architecture is
detection-first + LLM reasoning (OmniParser-style), NOT pure end-to-end VLM:

    screenshot -> detect elements (RT-DETR | heuristic CV | oracle)
               -> attach text (OCR)
               -> Set-of-Marks (numbered elements)
               -> Planner picks an ACTION on an ELEMENT ID   (LLM or rules)
               -> Executor taps/swipes/types via the device gateway
               -> Verifier checks vision diff + text + vehicle signals (VHAL)
               -> Self-Healing re-detects/re-plans on failure (4 tiers)
               -> Reporter aggregates the 4 required outputs

Modules map 1:1 to the six TEX agents:
    parser_nl  -> Parser        planner   -> Planner
    executor   -> Execution     verifier  -> Verification
    healer     -> Self-Healing  reporter  -> Report
    navigator  -> the per-test-case loop that wires them together
Perception stack: detect/ (backends), ocr, som. Infra: device, llm, artifacts.
"""
