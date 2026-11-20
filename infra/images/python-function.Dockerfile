FROM python:3.13.18-slim-bookworm
COPY src/conceptflowai/sandbox/bootstrap.py /opt/conceptflowai-python/bootstrap.py
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
WORKDIR /
ENTRYPOINT ["/usr/local/bin/python", "-I", "-B", "-u", "/opt/conceptflowai-python/bootstrap.py"]
CMD []
