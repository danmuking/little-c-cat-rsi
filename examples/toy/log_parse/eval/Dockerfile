FROM python:3.12-slim

# Copy zero-dependency rsi_eval SDK directly into site-packages (no network needed)
COPY packages/rsi-eval/src/rsi_eval /usr/local/lib/python3.12/site-packages/rsi_eval

# Install frozen evaluator and rubric owned by root with 0700/0600 permissions
COPY examples/toy/log_parse/eval /eval
RUN chown -R root:root /eval \
    && chmod 700 /eval \
    && chmod 600 /eval/rubric.yml /eval/main.py
