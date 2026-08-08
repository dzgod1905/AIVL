"""Category: vision - Vision-Based UI Navigation Agent units (challenge #7).

Four workflow-facing units wrap the vision/ library:
  tc_parser        Parser agent: NL test case -> structured steps
  ui_detector      Perception demo: screenshot -> elements + Set-of-Marks image
  ui_navigator     The full agent loop: detect -> plan -> execute -> verify ->
                   self-heal, per step, with screenshot evidence
  report_generator Report agent: run log -> the 4 judge-required outputs
"""
