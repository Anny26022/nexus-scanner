"""Compact wire representation; scanner records and calculations stay unchanged.

Floats keep 12 significant digits: the rest is floating-point noise that gzip cannot shrink.
"""
NESTED_FIELDS = ('presetMatches', 'metrics', 'financialMetadata', 'historyMetadata')
# Packed only when some row carries them, so snapshots without them are byte-for-byte as before.
OPTIONAL_NESTED_FIELDS = ('etf', 'earnings')


def compact(value):
    if isinstance(value, float):
        return float(f'{value:.12g}')
    if isinstance(value, dict):
        return {key: compact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [compact(item) for item in value]
    return value


def pack_records(records):
    keys = list(dict.fromkeys(key for row in records for key in row))
    return {
        'keys': keys,
        'values': [[row.get(key) for key in keys] for row in records],
        'missing': [[i for i, key in enumerate(keys) if key not in row] for row in records],
    }


def pack_snapshot(payload):
    rows = [dict(row) for row in payload['stocks']]
    nested = {}
    for field in (*NESTED_FIELDS, *(field for field in OPTIONAL_NESTED_FIELDS if any(isinstance(row.get(field), dict) for row in rows))):
        indexes = [i for i, row in enumerate(rows) if isinstance(row.get(field), dict)]
        nested[field] = {'indexes': indexes, 'table': pack_records([rows[i].pop(field) for i in indexes])}
    # `extended.values` gets a table of its own, so its field names are not repeated for every stock.
    indexes = [i for i, row in enumerate(rows)
               if isinstance(row.get('extended'), dict) and isinstance(row['extended'].get('values'), dict)]
    if indexes:
        nested['extendedValues'] = {'indexes': indexes, 'table': pack_records([rows[i]['extended']['values'] for i in indexes])}
        for i in indexes:
            rows[i]['extended'] = {key: value for key, value in rows[i]['extended'].items() if key != 'values'}
    return compact({
        **{key: value for key, value in payload.items() if key != 'stocks'},
        'stockEncoding': 'columnar-v1',
        'stocksTable': pack_records(rows),
        'nestedTables': nested,
    })


def snapshot_stocks(data):
    """Top-level stock rows of a plain or packed archive. Nested tables are not reattached."""
    if data.get('stockEncoding') is None:
        stocks = data.get('stocks') or []
        return list(stocks.values()) if isinstance(stocks, dict) else stocks
    if data['stockEncoding'] != 'columnar-v1':
        raise ValueError(f"Unknown snapshot encoding {data['stockEncoding']!r}")
    table = data['stocksTable']
    rows = []
    for row, missing in zip(table['values'], map(set, table['missing'])):
        rows.append({key: value for i, (key, value) in enumerate(zip(table['keys'], row)) if i not in missing})
    return rows
