from liteparse import LiteParse
import re


def test_ocrianano (documenttobeparsed) :
    ##documenttobeparsed="C:\\Users\\VANSH\\Downloads\\GST Registration-Certificate specimen.png"
    # Standard 15-character Indian GSTIN regex pattern
    gst_pattern = r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}\b"
    # Standard 10-character Indian PAN regex pattern
    pan_pattern = r"\b[A-Z]{5}[0-9]{4}[A-Z]{1}\b"
    # 1. Initialize the parser with OCRia-nano-1.5
    parser = LiteParse(ocr_backend="ocria-nano", output_format="text")

    # 2. Parse your image or PDF
    result = parser.parse(documenttobeparsed)
    gstmatch = re.search(gst_pattern, result.text)
    panmatch= re.search(pan_pattern, result.text)
    gstfound = False
    panfound = False
    if gstmatch:
        gstfound = True
        print(gstmatch.group(0))
        gstnametarget="Legal Name"
        for line in result.text.splitlines():

         if gstnametarget in line :
             legal_name = line.split("Legal Name", 1)[1].strip()
             print(legal_name)
          

    ##print(result.text)
    if panmatch:
        panfound = True
        print(panmatch.group(0))
        pannametarget = "/ Name"
        lines = result.text.splitlines()
        for i, line in enumerate(lines):
            if pannametarget in line:
                if i + 1 < len(lines):
                    print("pannametarget:", lines[i + 1].strip())


    # 3. Search line-by-line (case-insensitive)
    ##target = "Registration Number:"

    ##found = False

    ##for line in result.text.splitlines():
        ##if target in line.lower():
        ##if target in line :
            ##print("Found line:", line.strip())
            ##found = True

    if not gstfound:
        print("GST Number not found in the document.")
    if not panfound:
        print("PAN not found in the document.")



# This block ensures the function only runs when you execute this specific file directly
if __name__ == "__main__":
    #documenttobeparsed="C:\\Users\\vikas\\OneDrive\\Pictures\\GST Registration Certificate Sample.jpg"
    test_ocrianano (documenttobeparsed)
    


