.PHONY: test analyze charts check clean

test:
	python -m unittest discover -s tests -v

analyze:
	python scripts/analyze.py data/samples.jsonl --target 85 --toml

charts:
	python scripts/plot.py

check:
	python -m compileall -q scripts tests
	python -m unittest discover -s tests -v

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -name "*.pyc" -delete