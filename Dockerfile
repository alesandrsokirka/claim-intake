FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY claim_intake ./claim_intake
COPY web ./web
# editable install: the API serves web/ from next to the package
RUN pip install -e .
RUN useradd --create-home app
USER app
