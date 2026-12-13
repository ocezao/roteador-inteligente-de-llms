FROM python:3.12-slim
WORKDIR /srv/router
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && chown 10001:10001 /srv/router
COPY app/ app/
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
