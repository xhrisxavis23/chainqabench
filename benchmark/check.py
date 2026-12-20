"""Check package consistency, example scores and handling of Boolean values and JSON null."""
from pathlib import Path
from collections import Counter
import csv
import json
import score

root = Path(__file__).resolve().parent
items = list(csv.DictReader((root / 'ChainQABench_160_item.csv').open(encoding='utf-8')))
questions = [json.loads(s) for s in (root / 'questions.jsonl').read_text().splitlines()]
key, tol, weights = score.load_key(root)
assert len(items) == len(questions) == len(key) == 160
assert set(key) == {q['qid'] for q in questions} == {q['qid'] for q in items}
with (root / 'ChainQABench_160_answer_key.csv').open(encoding='utf-8') as stream:
    metadata = {row['qid']: row for row in csv.DictReader(stream)}
assert len({row['capability_axis'] for row in metadata.values()}) == 23
assert Counter(q['execution_path'] for q in questions) == {'in-context': 110, 'SQL': 50}
assert Counter((q['task'], q['source_dataset']) for q in questions) == {
    (task, source): 20
    for task in ('T1', 'T2', 'T3', 'T4')
    for source in ('20_QA', '30_QA')
}
for item, q in zip(items, questions):
    qid = q['qid']
    assert qid == item['qid'] and q['instruction'] == item['question']
    row = metadata[qid]
    assert q['source_dataset'] == item['source_dataset'] == row['source_dataset'], qid
    assert item['capability'].rsplit(' | ', 1)[-1] == row['capability_axis'], qid
    expected_path = 'in-context' if json.loads(row['parameters_json'] or '{}') else 'SQL'
    assert q['execution_path'] == expected_path, qid
    assert set(q['answer_fields']) == set(key[qid]) == set(weights[qid])
    assert sum(weights[qid].values()) == 100
    assert (root / q['system_prompt_path']).is_file()
    assert (root / 'rulebook' / (q['task'] + '_rulebook.md')).is_file()
for submission, expected in [(key, (160,943)), ({'T1-01': key['T1-01']}, (1,3)), ({}, (0,0))]:
    totals = score.summarize(score.score(submission, key, tol, weights))
    assert (totals['items_correct'], totals['fields_correct']) == expected
    print(f"{totals['items_correct']}/160 questions, {totals['fields_correct']}/943 fields")

# Booleans are distinct from all other JSON types, including integers 0 and 1.
for expected in (True, False):
    assert score.eq(expected, expected, 0)
    for invalid in (not expected, 0, 1, 2, 0.0, 1.0, "true", "false", "yes", "no",
                    "supported", "contradicted", "failed", "", None, [], {}):
        assert not score.eq(invalid, expected, 0)
        assert not score.eq([invalid], [expected], 0)
        assert not score.eq({"x": invalid}, {"x": expected}, 0)

# Invalid values must also lose their field weight and full-item credit.
roles = key['T2-21']['role_ok']
address = next(k for k, v in roles.items() if v is False)
for qid, field, value in [
    ('T3-08', 'victim_present', 'contradicted'),
    ('T3-19', 'success', 'failed'),
    ('T4-34', 'adjacent', 2),
    ('T1-08', 'privilege_event', [0, False, False, False]),
    ('T2-21', 'role_ok', {**roles, address: "false"}),
    ('T2-39', 'other_role', None),
    ('T1-08', 'privilege_event', [None, False, False, False]),
    ('T2-21', 'role_ok', {**roles, address: None}),
]:
    submission = {qid: {**key[qid], field: value}}
    result = score.score(submission, {qid: key[qid]}, tol, weights)[qid]
    assert result['fields'][field]['present']
    assert [f for f, v in result['fields'].items() if not v['ok']] == [field]
    assert not result['item_ok'] and result['weighted'] == 100 - weights[qid][field]
