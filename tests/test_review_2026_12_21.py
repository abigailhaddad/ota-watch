"""Bugs from the Dec 21, 2026 newsletter review, each kept from coming back."""
from ota_watch import digest

PICK = {"headline": "Pentagon books $65M equity investment in Hertha Metals",
        "why": "The WASHINGTON HEADQUARTERS SERVICES (WHS) new agreement obligated $65M in one action. "
               "DEPT OF THE NAVY / PAE MARITIME and NIWC ATLANTIC also appear; W6QK ACC-RI is an office code.",
        "records": [{"department": "DEPT OF DEFENSE", "contracting_agency": "WASHINGTON HEADQUARTERS SERVICES (WHS)",
                     "contracting_office": "WASHINGTON HEADQUARTERS SERVICES", "funding_agency": "DEPT OF THE NAVY",
                     "vendor": "PAE MARITIME", "obligated": 65000000.0},
                    {"contracting_office": "NIWC ATLANTIC", "vendor": "W6QK ACC-RI", "obligated": 0.0}]}


def test_fpds_all_caps_names_are_name_cased_in_a_picks_prose():
    """2026-12-21 issue: "The WASHINGTON HEADQUARTERS SERVICES (WHS) new agreement obligated $65M" on the page."""
    why = digest.shown(PICK, "why")
    assert "The Washington Headquarters Services (WHS) new agreement obligated $65M" in why, why
    assert "Dept of the Navy / PAE Maritime" in why and "NIWC Atlantic" in why, why
    assert "W6QK ACC-RI" in why, why                 # acronyms and codes are not "Acc-Ri"
    assert "WASHINGTON" not in why


def test_name_case_keeps_acronyms_and_firm_suffixes():
    assert digest.name_case("US SIIE LLC") == "US SIIE LLC"
    assert digest.name_case("HERTHA METALS, INC.") == "Hertha Metals, Inc."
    assert digest.name_case("W6QK ACC-APG-ORLANDO") == "W6QK ACC-APG-Orlando"
    assert digest.name_case("IMMEDIATE OFFICE OF THE SECRETARY OF DEFENSE") == "Immediate Office of the Secretary of Defense"
