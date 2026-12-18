FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

EXPOSE 8080

# 4 workers sized for the 2 GB machine; each loads pandas/Biopython/ViennaRNA.
CMD ["gunicorn", "app:app", "--bind", "0.0.0.0:8080", "--workers", "4", "--preload", "--timeout", "120"]
