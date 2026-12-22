"""HubSpot import schema.

Property names are HubSpot's internal names, which is what the CSV importer matches on when
you map columns. Kept in one small module per destination so adding Salesforce, Pipedrive or
Zoho later is a new file rather than a change to the migration logic.
"""

from __future__ import annotations

# canonical role -> (destination property, human label shown in the mapping document)
COMPANY_PROPERTIES = {
    "org_name": ("name", "Company name"),
    # No native company property holds a trading name or an email address. 'domain' and
    # 'hs_additional_domains' hold website domains (and 'domain' is HubSpot's company
    # dedupe key), so neither is used; these two go to custom properties named in notes().
    "dba": ("dba_name", "Trading / DBA name (custom property)"),
    "address": ("address", "Street address"),
    "city": ("city", "City"),
    "state": ("state", "State/Region"),
    "postcode": ("zip", "Postal code"),
    "phone": ("phone", "Phone number"),
    "email": ("company_email", "Company email (custom property)"),
    "date": ("createdate", "Create date"),
}

CONTACT_PROPERTIES = {
    "person_name": ("firstname", "First name"),
    "org_name": ("company", "Company name"),
    "address": ("address", "Street address"),
    "city": ("city", "City"),
    "state": ("state", "State/Region"),
    "postcode": ("zip", "Postal code"),
    "phone": ("phone", "Phone number"),
    "email": ("email", "Email"),
    "date": ("createdate", "Create date"),
}

# Columns added by this pipeline rather than mapped from the source. They exist so the
# client can trace any destination row back to its source rows after the load -- which is
# the difference between a migration you can audit and one you have to trust.
LINEAGE_PROPERTIES = {
    "source_record_id": "Legacy record ID",
    "merged_from_ids": "Legacy IDs merged into this record",
    "merged_record_count": "Number of legacy records merged",
    "match_confidence": "Match score of the weakest merge in this group",
}

NAME = "hubspot"
OBJECT_DEFAULT = "company"


def properties(object_type: str = OBJECT_DEFAULT) -> dict[str, tuple[str, str]]:
    if object_type == "company":
        return COMPANY_PROPERTIES
    if object_type == "contact":
        return CONTACT_PROPERTIES
    raise ValueError(f"unknown HubSpot object type: {object_type!r}")


def notes() -> list[str]:
    """Caveats that belong in the mapping document, not in a code comment.

    Every one of these has caused a real re-import somewhere.
    """
    return [
        "HubSpot deduplicates companies on domain and contacts on email. If those are empty "
        "the importer creates a new record every time, so a re-run after a partial failure "
        "duplicates everything it already loaded. Import once, verify, then reconcile.",
        "'createdate' is settable on import but HubSpot ignores it on some plans and stamps "
        "the import time instead. Confirm on a 10-row test import before loading in full.",
        "The DBA/trading name and a company's email address have no native company property. "
        "They are mapped here to 'dba_name' and 'company_email', which must exist as custom "
        "properties, or they will be dropped silently on import.",
        "Country is not mapped: the source has no country column, and defaulting it to 'US' "
        "would be inventing data. Set it in HubSpot after load if every record is domestic.",
        "Import in batches of no more than 100,000 rows; larger files time out.",
    ]
