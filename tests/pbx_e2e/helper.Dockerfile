FROM python:3.11-slim
COPY *.py /usr/local/lib/python3.11/site-packages/pbx_helper/
USER 999:996
ENTRYPOINT ["python", "-I", "-m", "pbx_helper"]
