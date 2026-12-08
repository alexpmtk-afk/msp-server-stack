"""Exact additive patch for the existing canonical journal, not a second ledger.

Keep the installed journal's other business rules byte-for-byte. Installation
must pin its preimage hash and validate this candidate on a SQLite backup.
"""
SUBJECT_ANCHOR = """            if item['entity_kind'] == 'campaign':
                item['resolution_state'] = 'identified' if item['campaign_id'] else 'unresolved'
"""
SUBJECT_REPLACEMENT = """            if item['entity_kind'] == 'campaign':
                item['resolution_state'] = 'identified' if item['campaign_id'] else 'unresolved'
                # MSP_ADVERTISING_LIVE_V1_20261130: keep campaign identity, never invent SKU.
                scopes = set()
                for action in sources['actions']:
                    if action['signal_id'] != s['id'] or not action['cabinet']:
                        continue
                    details = json.loads(action['evidence_json']).get('structured_details') or {}
                    if str(details.get('campaign_id', '')) == item['campaign_id']:
                        scopes.add((action['marketplace'], CABINET_STORES.get(str(action['cabinet']), action['cabinet'])))
                if len(scopes) == 1:
                    item['marketplace'], item['store_key'] = next(iter(scopes))
"""
ACTION_ANCHOR = """        if len(candidates) == 1:
            row['subject_key'] = candidates[0]['item_key']
"""
ACTION_REPLACEMENT = """        if code in ('SIG-021', 'SIG-022') and structured.get('campaign_id') is not None:
            campaign_id = str(structured['campaign_id'])
            row['operation_kind'], row['metric'] = 'advertising_pause', 'campaign_status'
            row['sku'], row['internal_article'], row['product_name'] = None, None, None
            row['external_job_id'], row['external_command_id'] = None, None
            row['after_json'] = _json({key: structured.get(key) for key in ('campaign_id', 'pause_status', 'sheet_status', 'metrics')})
            row['verification_state'] = 'wb_response_confirmed' if structured.get('pause_status') == 'paused' else 'not_confirmed'
            # A server pause response is not an independent live campaign read.
            candidates = [subject for subject in subjects
                          if subject['signal_id'] == action['signal_id']
                          and subject['entity_kind'] == 'campaign'
                          and subject['campaign_id'] == campaign_id
                          and (row['marketplace'] is None or subject['marketplace'] == row['marketplace'])
                          and (row['store_key'] is None or subject['store_key'] == row['store_key'])]
        if len(candidates) == 1:
            row['subject_key'] = candidates[0]['item_key']
"""


def patch_source(text):
    """Fail closed on drift or a duplicate installation."""
    if 'MSP_ADVERTISING_LIVE_V1_20261130: keep campaign identity' in text:
        raise ValueError('Advertising journal already patched; verify rather than replay')
    if text.count(SUBJECT_ANCHOR) != 1 or text.count(ACTION_ANCHOR) != 1:
        raise ValueError('Existing canonical journal source drift')
    candidate = text.replace(SUBJECT_ANCHOR, SUBJECT_REPLACEMENT).replace(ACTION_ANCHOR, ACTION_REPLACEMENT)
    compile(candidate, '<advertising-journal-candidate>', 'exec')
    return candidate
