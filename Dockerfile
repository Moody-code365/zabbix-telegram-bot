FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 MPLCONFIGDIR=/tmp/mpl
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY bot/ ./
# Контейнер стартует от root только чтобы поправить права на ./data, потом бот сам переходит на uid 1000
RUN useradd -u 1000 -m bot && mkdir -p /data && chown bot /data
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3)"
CMD ["python", "main.py"]
