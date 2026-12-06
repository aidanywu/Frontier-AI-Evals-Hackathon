#!/bin/bash
set -u
mkdir -p /logs/verifier
python3 /tests/grade.py /tests/reference.json /app/answer.json /logs/verifier
