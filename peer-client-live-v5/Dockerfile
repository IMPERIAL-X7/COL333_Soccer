FROM --platform=linux/amd64 python:3.11-slim-bookworm
WORKDIR /opt/football-peer
COPY . .
RUN pip install --no-cache-dir -r requirements.txt && python -c "import json,pathlib; m=json.load(open('engine-manifest.json')); [(pathlib.Path(p).chmod(0o755 if v['executable'] else 0o644)) for p,v in m['files'].items()]"
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
ENTRYPOINT ["python", "tournament/server.py"]
