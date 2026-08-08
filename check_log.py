import json
from pathlib import Path

art_dir = Path(r'C:\Users\Lenovo\Downloads\AIVL\AIVL\ai-multi-agent\artifacts\nav_20260802_172119_d902')
with open(art_dir / 'execution_log.json', encoding='utf-8') as f:
    log = json.load(f)

s3 = log.get('steps', [])[2]
print("Replan:", json.dumps(s3.get('plan_retry'), indent=2))