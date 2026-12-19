"""Run with Python 3, PyYAML and jsonschema. Checks kit consistency, not a live API."""
import csv, json, re, yaml
from pathlib import Path
from jsonschema import Draft202012Validator
root=Path(__file__).resolve().parent
c=json.loads((root/'contracts.json').read_text())
for k,n in [('RuleRegister',23),('SearchLog',16),('HistoricalSourceLog',11)]:
    header=c['headers'][k]
    assert len(set(header))==len(header)==n
    assert list(csv.reader((root/'templates'/(k+'.csv')).open()))==[header]
rows=list(csv.DictReader((root/'SyntheticRules.csv').open()))
assert len(rows)==2 and rows[0]['Provision ID']==rows[1]['Provision ID']
for i,row in enumerate(rows):
    assert list(row)==c['headers']['RuleRegister'] and all(row.values())
    assert row['Rule ID']==str(501+i)
    assert row['Allocative Value'] in row['Exact Original-Language Evidence']
    for k,v in c['allowed'].items():
        if k in row: assert row[k] in v
spec=yaml.safe_load((root/'openapi.yaml').read_text())
schemas=spec['components']['schemas']
for ref in re.findall(r'"\$ref": "([^"]+)"',json.dumps(spec)):
    assert ref.split('/')[-1] in schemas
for schema in schemas.values(): Draft202012Validator.check_schema(schema)
assert len(spec['paths'])==11
for route,methods in spec['paths'].items():
    for method,op in methods.items():
        if method=='post': assert any(x['name']=='Idempotency-Key' for x in op['parameters'])
        assert ('{id}' in route)==any(x['in']=='path' for x in op['parameters'])
print('Three headers, two synthetic rows, API schema syntax and internal references passed.')
