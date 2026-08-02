FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

ARG REQUIREMENTS_FILE=requirements/base.txt

WORKDIR /app

RUN addgroup --system --gid 10001 appgroup \
    && adduser --system --uid 10001 --ingroup appgroup --home /home/appuser appuser

COPY requirements ./requirements
RUN python -m pip install --upgrade pip \
    && python -m pip install -r "${REQUIREMENTS_FILE}"

COPY --chown=appuser:appgroup . .
RUN chmod +x scripts/*.sh

USER appuser

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000"]
