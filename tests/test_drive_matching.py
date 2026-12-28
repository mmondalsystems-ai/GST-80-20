"""Conservative invoice filename matching tests."""
from app.google_drive import folder_relevant, match_details, matches


def main():
    assert matches("INV-42", "copy_INV42_scan.pdf", ["Example Supplier"])
    assert matches("0220/SH/26-27", "MICRO MEDIA INFOWAY (0220 SH 26-27).pdf",
                   ["Micro Media Infoway"])

    # Short numeric values must not match dates or a different supplier's invoice.
    assert not matches("1004", "ANIT GIRI AG OSWL 01 21-22_20211004_0001.pdf",
                       ["Cash - Site"])
    assert not matches("1006", "TAHU WATER PROOFING & TILES (1006).pdf",
                       ["Cash - Site"])
    assert matches("1006", "TAHU WATER PROOFING & TILES (1006).pdf",
                   ["Tahu Water Proofing & Tiles"])

    matched, score, reason = match_details(
        "0577/MMI/26-27", "MICRO MEDIA INFOWAY (0578 MMI 26-27).pdf",
        ["Micro Media Infoway"])
    assert matched and score < 1 and "Approximate" in reason

    assert not matches("1", "Vendor invoice 1.pdf", ["Vendor"])

    # Supporting 80:20 attributes deterministically rank otherwise similar files.
    plain = match_details("INV-42", "INV42.pdf", ["Example Supplier"])[1]
    supported = match_details(
        "INV-42", "Example Supplier INV42 Project Alpha 27ABCDE1234F1Z5.pdf",
        ["Example Supplier"], projects=["Project Alpha"],
        gstins=["27ABCDE1234F1Z5"])[1]
    assert supported > plain

    # Supplier/project folder names are usable even when the PDF name is generic.
    matched, score, reason = match_details(
        "INV-42", "INV42.pdf", ["Example Supplier"],
        projects=["Project Alpha"], drive_path="Project Alpha/Example Supplier")
    assert matched and score > plain and "party/ledger" in reason

    assert folder_relevant("FY 2026-27", "2026-2027")
    assert folder_relevant("2026-2027", "2026-2027")
    assert not folder_relevant("FY 2025-26", "2026-2027")
    assert not folder_relevant("2024-2025", "2026-2027")
    assert folder_relevant("August invoices", "2026-2027")
    assert folder_relevant("Micro Media Infoway 2024", "2026-2027")
    print("PASS: Drive invoice matching is conservative and supplier-aware")


if __name__ == "__main__":
    main()
