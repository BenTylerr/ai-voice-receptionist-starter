FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY config ./config
COPY src ./src
COPY app.py ./app.py

ENV PYTHONPATH=/app/src
EXPOSE 8000

CMD ["uvicorn", "voice_router.api:app", "--host", "0.0.0.0", "--port", "8000"]
