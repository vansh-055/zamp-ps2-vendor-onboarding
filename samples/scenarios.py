"""The sample vendors (PLAN.md section 8). Everything here is made up.

Each scenario has only its one intended problem. The "true" values of every
document are kept here, so the reader's answers can be compared with them.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from app.models import DocumentFields, KnownVendor, Owner, VendorForm

# a GST certificate picture found online; its numbers are placeholders
GST_SPECIMEN = Path(__file__).parent / "specimens" / "gst_certificate_specimen.jpg"
GSTIN_CHARACTERS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


@dataclass
class SampleDoc:
    doc_type: str
    filename: str
    truth: DocumentFields
    # Printed on the page only; the AI is not expected to return these.
    extra_rows: list[tuple[str, str]] = field(default_factory=list)
    footnote: str | None = None
    picture: Path | None = None  # printed instead of drawing the page ourselves


@dataclass
class Scenario:
    id: str
    title: str
    organisation_id: str
    form: VendorForm
    documents: Callable[[date], list[SampleDoc]]
    expected_status: str
    expected_check: str | None = None  # main failed check, if not simply approved
    replacement: Callable[[date], SampleDoc] | None = None  # second submission
    second_status: str | None = None
    also_fails: tuple[str, ...] = ()  # other checks that fail besides the main one

    @property
    def menu_label(self) -> str:
        """For the sample list: "Kestrelvale Medisupply: everything correct"."""
        name = self.form.legal_name.removesuffix(" Limited").removesuffix(" Private")
        title = self.title
        if title[1].islower():  # keep "PAN" and "IT" in capitals
            title = title[0].lower() + title[1:]
        return f"{name}: {title}"


def make_gstin(state_code: str, pan: str) -> str:
    """State code + PAN + entity number + 'Z' + the standard base-36 check digit."""
    first_14 = f"{state_code}{pan}1Z"
    total = 0
    for position, character in enumerate(first_14):
        factor = 1 if position % 2 == 0 else 2
        product = GSTIN_CHARACTERS.index(character) * factor
        total += product // 36 + product % 36
    return first_14 + GSTIN_CHARACTERS[(36 - total % 36) % 36]


def days(today: date, number: int) -> date:
    return today + timedelta(days=number)


def document(doc_type, filename=None, *, extra_rows=None, footnote=None, **values) -> SampleDoc:
    """A sample document. Certificates and letters are stamped and signed unless said otherwise."""
    values.setdefault("stamped", True)
    values.setdefault("signed", True)
    truth = DocumentFields(seen_type=doc_type, readable=True, **values)
    return SampleDoc(doc_type, filename or f"{doc_type}.pdf", truth, extra_rows or [], footnote)


# ---- documents that almost every vendor has --------------------------------

def pan_card(name, pan, pan_date=None):
    return document("pan_card", name=name, pan=pan, pan_date=pan_date, stamped=False, signed=False,
                    issuer="Demo Tax Records Office")


def gst_certificate(today, name, gstin):
    return document("gst_certificate", name=name, gstin=gstin, issue_date=days(today, -900),
                    issuer="Demo Goods and Services Tax Office")


def bank_letter(today, name, account_number, ifsc):
    return document("bank_letter", name=name, account_number=account_number, ifsc=ifsc,
                    document_number=f"DB/LTR/{account_number[-6:]}", issuer="Demo Bank",
                    issue_date=days(today, -20))


def cancelled_cheque(name, account_number, ifsc):
    return document("cancelled_cheque", name=name, account_number=account_number, ifsc=ifsc,
                    document_number="000417", issuer="Demo Bank", stamped=False, signed=False)


def incorporation_certificate(today, name, number):
    return document("incorporation_certificate", name=name, document_number=number,
                    issuer="Demo Registrar of Companies", issue_date=days(today, -2000))


def basic_documents(today, form: VendorForm, pan_name=None):
    """PAN card, GST certificate and bank letter that agree with the form."""
    return [
        pan_card(pan_name or form.legal_name, form.pan, form.pan_date),
        gst_certificate(today, form.legal_name, form.gstin),
        bank_letter(today, form.legal_name, form.account_number, form.ifsc),
    ]


def company_documents(today, form: VendorForm, company_number: str):
    return basic_documents(today, form) + [
        incorporation_certificate(today, form.legal_name, company_number)
    ]


def dealer_authorisation(today, name, number):
    return document("dealer_authorisation", name=name, document_number=number,
                    issuer="Vantrel Devices",
                    issue_date=days(today, -100), expiry_date=days(today, 500))


def quality_certificate(today, name, standard, number):
    return document("quality_certificate", name=name, standard=standard, document_number=number,
                    issuer="Demo Certification Bureau",
                    issue_date=days(today, -300), expiry_date=days(today, 750))


def nda(today, name, number):
    return document("nda", name=name, document_number=number,
                    issue_date=days(today, -10), expiry_date=days(today, 1085))


def ownership_declaration(today, name, number, owners):
    return document("ownership_declaration", name=name, document_number=number,
                    owners=owners, issue_date=days(today, -15))


# ---- vendor forms ----------------------------------------------------------

def make_form(*, legal_name, company_type, role, category, pan, account_number, ifsc,
              contact_name, state_code="27", gstin=None, **more) -> VendorForm:
    return VendorForm(
        legal_name=legal_name, company_type=company_type, role=role, category=category,
        pan=pan, gstin=gstin or make_gstin(state_code, pan),
        account_number=account_number, ifsc=ifsc, contact_name=contact_name,
        contact_email=f"{contact_name.split()[0].lower()}@example.com", **more)


FORM_1 = make_form(
    legal_name="Kestrelvale Medisupply Private Limited", company_type="private_limited",
    role="dealer", category="consumables", pan="AAKCK4821Q",
    account_number="501100234871", ifsc="DEMO0000101", contact_name="Meera Kulkarni",
    directors=["Meera Kulkarni", "Harish Bendre"], pan_date=date(2014, 6, 12))

FORM_2 = make_form(
    legal_name="Orvanta Pharma Distributors Private Limited", company_type="private_limited",
    role="dealer", category="medicines", pan="ABDCO7354M",
    account_number="501100559302", ifsc="DEMO0000102", contact_name="Farhan Qureshi",
    directors=["Farhan Qureshi", "Leena Matkar"])

FORM_3 = make_form(
    legal_name="Bluefern Surgicals Private Limited", company_type="private_limited",
    role="dealer", category="consumables", pan="AACCB6190H",
    account_number="501100781645", ifsc="DEMO0000103", contact_name="Devika Rane",
    directors=["Devika Rane", "Omkar Phadke"],
    # A valid GSTIN, but it belongs to a different company's PAN.
    gstin=make_gstin("27", "AAFCT2208L"))

FORM_4 = make_form(
    legal_name="Marigold Dialysis Supplies Private Limited", company_type="private_limited",
    role="dealer", category="consumables", pan="AAHCM3047D",
    account_number="501100902218", ifsc="DEMO0000104", contact_name="Rohan Vaidehar",
    directors=["Rohan Vaidehar", "Sunita Vaidehar"])

# Same bank account as the blacklisted "Crestmoor Lifecare".
SHARED_ACCOUNT = "501100347790"

FORM_5 = make_form(
    legal_name="Silverpine Healthcare Private Limited", company_type="private_limited",
    role="dealer", category="consumables", pan="AAJCS9912F",
    account_number=SHARED_ACCOUNT, ifsc="DEMO0000105", contact_name="Nitin Sarang",
    directors=["Nitin Sarang", "Pooja Iyer"])

FORM_6 = make_form(
    legal_name="Tessellate Precision Components Private Limited", company_type="private_limited",
    role="manufacturer", category="medical_equipment", pan="AAGCT5528K",
    account_number="501100615083", ifsc="DEMO0000106", contact_name="Anil Deshmane",
    directors=["Anil Deshmane", "Kavita Joglekar"],
    owners=[Owner(name="Anil Deshmane", country="India", percent=70),
            Owner(name="Li Wenhao", country="China", percent=30)])

FORM_7 = make_form(
    legal_name="Hollowbrook Civil Works", owner_name="Suresh Kanade",
    company_type="proprietorship", role="subcontractor", category="civil_works",
    pan="BKRPK7718R", account_number="501100128456", ifsc="DEMO0000107",
    contact_name="Suresh Kanade", owners=[Owner(name="Suresh Kanade", country="India", percent=100)])

FORM_8 = make_form(
    legal_name="Quillon Aerotools Private Limited", company_type="private_limited",
    role="manufacturer", category="machined_parts", pan="AADCQ8263N", state_code="29",
    account_number="501100470927", ifsc="DEMO0000108", contact_name="Vivek Hegde",
    directors=["Vivek Hegde", "Asha Shenoy"],
    owners=[Owner(name="Vivek Hegde", country="India", percent=60),
            Owner(name="Asha Shenoy", country="India", percent=40)])

FORM_9 = make_form(
    legal_name="Fernridge Polymers Limited", company_type="public_limited",
    role="manufacturer", category="raw_materials", pan="AABCF1475J", state_code="24",
    account_number="501100836514", ifsc="DEMO0000109", contact_name="Jignesh Patel",
    directors=["Jignesh Patel", "Ritu Saxena"], msme=True)

FORM_10 = make_form(
    legal_name="Lumora Softworks", company_type="partnership",
    role="service_provider", category="software_development", pan="AAEFL6039P", state_code="36",
    account_number="501100293768", ifsc="DEMO0000110", contact_name="Sneha Reddy",
    handles_data=True)

FORM_11 = make_form(
    legal_name="Gravelstone Medical Traders Private Limited", company_type="private_limited",
    role="dealer", category="consumables", pan="AAQCG3381B",
    account_number="501100758139", ifsc="DEMO0000111", contact_name="Imran Shaikh",
    directors=["Imran Shaikh", "Tara Menon"])

FORM_12 = make_form(
    legal_name="Aditya Enterprises", owner_name="Nisha Verma", company_type="proprietorship",
    role="dealer", category="consumables", pan="ABCDE1234F", account_number="501100364025",
    ifsc="DEMO0000112", contact_name="Nisha Verma",
    owners=[Owner(name="Nisha Verma", country="India", percent=100)],
    # as printed on the picture: a placeholder, so its check digit is wrong
    gstin="22ABCDE1234F1Z5")

# A small company with no GST. Like many owner-run firms, it banks through the owner's own account.
FORM_13 = make_form(
    legal_name="Quillon Healthcare Services Private Limited", company_type="private_limited",
    role="dealer", category="consumables", pan="AAQCQ5512K",
    account_number="501100417836", ifsc="DEMO0000113", contact_name="Anand Joglekar",
    directors=["Anand Joglekar", "Mrudula Joglekar"]).model_copy(update={"gstin": None})

# The same situation as scenario 13, but a one-person shop: the owner is the business,
# so the owner's own account is normal and the PAN on the card is the owner's own.
FORM_14 = make_form(
    legal_name="Harbour Lane Medical Traders", owner_name="Kavita Desai", company_type="proprietorship",
    role="dealer", category="consumables", pan="AAZPD7342H", account_number="501100628194",
    ifsc="DEMO0000114", contact_name="Kavita Desai",
    owners=[Owner(name="Kavita Desai", country="India", percent=100)]).model_copy(update={"gstin": None})




# ---- documents for each scenario -------------------------------------------

def documents_1(today):
    name = FORM_1.legal_name
    return company_documents(today, FORM_1, "U51909MH2021PTC000101") + [
        dealer_authorisation(today, name, "VD/AUTH/1041")]


def drug_licence(today, filename, issued, expires):
    return document("drug_licence", filename, name=FORM_2.legal_name,
                    document_number="DL-MH-20B-004512", issuer="Demo State Drugs Control Office",
                    issue_date=days(today, issued), expiry_date=days(today, expires))


def documents_2(today):
    return company_documents(today, FORM_2, "U52310MH2019PTC000202") + [
        dealer_authorisation(today, FORM_2.legal_name, "VD/AUTH/2087"),
        drug_licence(today, "drug_licence.pdf", issued=-1813, expires=12)]


def renewed_drug_licence(today):
    return drug_licence(today, "drug_licence_renewed.pdf", issued=-2, expires=1824)


def documents_3(today):
    return company_documents(today, FORM_3, "U33112MH2020PTC000303") + [
        dealer_authorisation(today, FORM_3.legal_name, "VD/AUTH/3012")]


def documents_4(today):
    docs = company_documents(today, FORM_4, "U51397MH2022PTC000404") + [
        dealer_authorisation(today, FORM_4.legal_name, "VD/AUTH/4066")]
    # The problem: the account is in a director's own name.
    docs[2] = bank_letter(today, "Rohan Vaidehar", FORM_4.account_number, FORM_4.ifsc)
    return docs


def documents_5(today):
    return company_documents(today, FORM_5, "U85100MH2024PTC000505") + [
        dealer_authorisation(today, FORM_5.legal_name, "VD/AUTH/5120")]


def documents_6(today):
    """One set of files, used by both the hospital and the defence scenario."""
    name = FORM_6.legal_name
    return company_documents(today, FORM_6, "U29253MH2018PTC000606") + [
        quality_certificate(today, name, "AS9100", "DCB-AS-60817"),
        ownership_declaration(today, name, "TPC/OWN/06", FORM_6.owners),
        nda(today, name, "NDA/TPC/2206")]


def documents_7(today):
    # Insurance is left out on purpose: it is to follow.
    name = FORM_7.legal_name
    return basic_documents(today, FORM_7, pan_name=FORM_7.owner_name) + [
        document("pf_registration", name=name, document_number="PF/PUN/0071842",
                 issuer="Demo Provident Fund Office", issue_date=days(today, -700)),
        document("esi_registration", name=name, document_number="ESI-33000718420000",
                 issuer="Demo Employees Insurance Office", issue_date=days(today, -700)),
        document("labour_licence", name=name, document_number="LL/PUN/2291",
                 issuer="Demo Labour Commissioner Office",
                 issue_date=days(today, -60), expiry_date=days(today, 305))]


def documents_8(today):
    name = FORM_8.legal_name
    return company_documents(today, FORM_8, "U29220KA2017PTC000808") + [
        # The problem: a valid certificate, but not the aerospace one.
        quality_certificate(today, name, "ISO 9001", "DCB-QM-80233"),
        ownership_declaration(today, name, "QAT/OWN/08", FORM_8.owners),
        nda(today, name, "NDA/QAT/0808")]


def documents_9(today):
    name = FORM_9.legal_name
    return [
        pan_card(name, FORM_9.pan),
        gst_certificate(today, name, FORM_9.gstin),
        cancelled_cheque(name, FORM_9.account_number, FORM_9.ifsc),
        incorporation_certificate(today, name, "L25200GJ2009PLC000909"),
        document("udyam_certificate", name=name, document_number="UDYAM-GJ-01-0090909",
                 issuer="Demo Small Enterprise Registry", issue_date=days(today, -600)),
        document("factory_licence", name=name, document_number="FL/GJ/4418",
                 issuer="Demo Factory Inspectorate",
                 issue_date=days(today, -200), expiry_date=days(today, 530)),
        quality_certificate(today, name, "ISO 9001", "DCB-QM-90514")]


def documents_10(today):
    name = FORM_10.legal_name
    return basic_documents(today, FORM_10) + [
        document("partnership_deed", name=name, document_number="PD/HYD/1190",
                 issue_date=days(today, -1500),
                 extra_rows=[("Partner", "Sneha Reddy (50%)"), ("Partner", "Karthik Rao (50%)")]),
        document("contract", name=name, document_number="MSA/LS/0042",
                 issue_date=days(today, -5), expiry_date=days(today, 725)),
        nda(today, name, "NDA/LS/1010"),
        document("security_certificate", name=name, standard="ISO 27001",
                 document_number="DCB-IS-10077", issuer="Demo Certification Bureau",
                 issue_date=days(today, -250), expiry_date=days(today, 845))]


def documents_11(today):
    return company_documents(today, FORM_11, "U51900MH2025PTC001111") + [
        dealer_authorisation(today, FORM_11.legal_name, "VD/AUTH/1188")]


def documents_12(today):
    """The GST certificate is the picture; the truth is what is printed on it."""
    form = FORM_12
    gst = document("gst_certificate", name="ADITYA ENTERPRISES", gstin=form.gstin,
                   issue_date=date(2024, 6, 5), issuer="Government of India")
    gst.picture = GST_SPECIMEN
    return [
        pan_card(form.owner_name, form.pan),
        gst,
        bank_letter(today, form.legal_name, form.account_number, form.ifsc),
        dealer_authorisation(today, form.legal_name, "VD/AUTH/1290"),
    ]


BLACKLIST = [
    KnownVendor(vendor_id="BL-001", legal_name="Crestmoor Lifecare Private Limited",
                pan="AAZCC5104E", account_number=SHARED_ACCOUNT,
                directors=["Gautam Birje", "Neha Saldanha"],
                reason="Supplied substandard consumables"),
    KnownVendor(vendor_id="BL-002", legal_name="Ashgrove Enterprises Private Limited",
                pan=FORM_11.pan, account_number="501100004402",
                directors=["Prakash Wagle"], reason="Submitted forged invoices"),
]

def documents_13(today):
    """PAN card of the company, and a bank letter for the owner's own account. No GST papers."""
    form = FORM_13
    return [
        pan_card(form.legal_name, form.pan),
        bank_letter(today, "Anand Joglekar", form.account_number, form.ifsc),
        incorporation_certificate(today, form.legal_name, "U86900MH2023PTC000613"),
        dealer_authorisation(today, form.legal_name, "VD/AUTH/5813"),
    ]


def documents_14(today):
    """PAN card and bank letter in the owner's own name. No GST papers."""
    form = FORM_14
    return [
        pan_card(form.owner_name, form.pan),
        bank_letter(today, "Ms. Kavita R. Desai", form.account_number, form.ifsc),
        dealer_authorisation(today, form.legal_name, "VD/AUTH/6204"),
    ]


SCENARIOS = [
    Scenario("1", "Everything correct", "hospital", FORM_1, documents_1, "approved"),
    Scenario("2", "Drug licence about to expire, then renewed", "hospital", FORM_2, documents_2,
             "pending", "document_expiry", renewed_drug_licence, "approved"),
    Scenario("3", "PAN and GSTIN belong to different companies", "hospital", FORM_3,
             documents_3, "pending", "gstin_contains_pan"),
    Scenario("4", "Bank account in a director's name", "hospital", FORM_4, documents_4,
             "pending", "bank_name_matches"),
    Scenario("5", "Same bank account as a blacklisted vendor", "hospital", FORM_5, documents_5,
             "pending", "blacklist_link"),
    Scenario("6a", "Precision parts maker, 30% foreign owner (hospital)", "hospital", FORM_6,
             documents_6, "approved"),
    Scenario("6b", "The same vendor, applying to a defence buyer", "defence",
             FORM_6.model_copy(update={"category": "machined_parts"}), documents_6,
             "pending", "ownership"),
    Scenario("7", "Sub-contractor, insurance to follow", "construction", FORM_7, documents_7,
             "approved", "required_documents"),
    Scenario("8", "Machined parts with ISO 9001 but no AS9100", "defence", FORM_8, documents_8,
             "pending", "certificate_fits_work"),
    Scenario("9", "Manufacturer, everything correct", "manufacturer", FORM_9, documents_9,
             "approved"),
    Scenario("10", "IT services firm, everything correct", "it_services", FORM_10, documents_10,
             "approved"),
    Scenario("11", "PAN is on the blacklist", "hospital", FORM_11, documents_11,
             "rejected", "blacklist_pan"),
    Scenario("12", "Real GST form layout, placeholder numbers", "hospital", FORM_12, documents_12,
             "pending", "gstin_format", also_fails=("pan_holder_type",)),
    Scenario("13", "No GST, company account in a director's name", "hospital", FORM_13, documents_13,
             "pending", "bank_name_matches"),
    Scenario("14", "No GST, proprietor banks in their own name", "hospital", FORM_14, documents_14,
             "approved"),
]
