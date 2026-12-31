import io, json, re, sys, time
import ollama
from pathlib import Path
from PIL import Image

def prepare_image(image_path, max_side=1280):
    with Image.open(image_path) as img:
        img = img.convert("RGB")
        if max(img.size) > max_side:
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO(); img.save(buf, format="JPEG", quality=90)
        return buf.getvalue()

def validate_ifsc(ifsc):
    return bool(ifsc) and bool(re.match(r"^[A-Z]{4}0[A-Z0-9]{6}$", ifsc.strip().upper()))

PROMPT = """Examine this image carefully and respond ONLY with a valid JSON object.
1. Determine if the image is a bank cheque (look for bank branding, payee line, IFSC, account number box, signature line, and MICR band at the bottom).
2. If it is a bank cheque, extract:
   - "is_bank_cheque": true or false
   - "ifsc_code": the 11-character IFSC code (or null if not found)
   - "account_number": the bank account number as digits only (or null if not found)
   - "account_holder_name": the printed name of the account holder near the signature/account area (or null if not found)

Output format:
{
  "is_bank_cheque": true,
  "ifsc_code": "SBIN0001234",
  "account_number": "12345678901",
  "account_holder_name": "JOHN DOE"
}"""

def analyze_cheque(image_path):
    response = ollama.chat(model="openbmb/minicpm-ocr1.0",
        messages=[{"role": "user", "content": PROMPT, "images": [prepare_image(image_path)]}],
        format="json", options={"temperature": 0.0, "num_ctx": 4096})
    result = json.loads(response["message"]["content"])
    if result.get("is_bank_cheque"):
        raw = result.get("ifsc_code")
        if raw:
            c = raw.strip().upper().replace(" ", "")
            if len(c) == 11 and c[4] == "O":
                c = c[:4] + "0" + c[5:]
            result["ifsc_code"] = c
        result["is_valid_ifsc_format"] = validate_ifsc(result.get("ifsc_code"))
    return result

if __name__ == "__main__":
    for path in sys.argv[1:]:
        start = time.time()
        print(Path(path).name, json.dumps(analyze_cheque(path), indent=1), f"[{time.time()-start:.0f}s]")
