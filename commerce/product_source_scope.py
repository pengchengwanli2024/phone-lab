"""Scope bindings for Ozon catalog facts stored in the business source ledger."""

OZON_CATALOG_STORE = 'ozon-live'


def ozon_catalog_scope(case_id):
    return {'platform': 'ozon', 'store_ref': OZON_CATALOG_STORE, 'subject_ref': case_id}


def ozon_catalog_origin(case_id):
    return 'private-export:ozon-' + case_id


def is_ozon_catalog_fact(document, case_id):
    return (document['scope'] == ozon_catalog_scope(case_id)
            and document['origin_ref'] == ozon_catalog_origin(case_id))
