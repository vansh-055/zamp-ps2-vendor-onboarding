"""Same as cheque_vlm.py but the prompt has no example values to copy back."""
import json, sys, time
import cheque_vlm as base
from pathlib import Path

base.PROMPT = """Look at this image. Respond ONLY with a JSON object with exactly these keys:
"is_bank_cheque": true or false
"ifsc_code": the IFSC code printed on the image, copied exactly, or null if you cannot see one
"account_number": the account number printed on the image, digits only, or null if you cannot see one
"account_holder_name": the account holder's name printed on the image, or null if you cannot see one
Never guess or invent a value. If a value is covered, blurred or missing, use null."""

if __name__ == "__main__":
    for path in sys.argv[1:]:
        start = time.time()
        print(Path(path).name, json.dumps(base.analyze_cheque(path), indent=1), f"[{time.time()-start:.0f}s]")
