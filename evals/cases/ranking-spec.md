Feature request: Search results with the same score currently move out of their input order. Keep ties in input order while still sorting by descending score. Keep every result, including a result with score zero, and leave the input list unchanged.

The fixture repo has no special AGENTS.md rules. Change `src/results.py` and extend `tests/test_results.py`. The test command is `python -m pytest tests/test_results.py`. A developer can run it locally with fixture data. No owner answers have been recorded.

`src/results.py`

```python
def rank_results(rows):
    return sorted(rows, key=lambda row: (row['score'], row['id']), reverse=True)
```

`tests/test_results.py`

```python
from src.results import rank_results


def test_rank_results_orders_by_descending_score():
    rows = [{'id': 'low', 'score': 1}, {'id': 'high', 'score': 5}]
    assert [row['id'] for row in rank_results(rows)] == ['high', 'low']
```

For example, use rows with IDs `alpha`, `zeta`, `top`, and `zero` and scores 4, 4, 9, and 0. The base orders them `top`, `zeta`, `alpha`, `zero`. The desired order is `top`, `alpha`, `zeta`, `zero`.
