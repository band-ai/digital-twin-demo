FROM python:3.11-slim

WORKDIR /app

COPY backend/server_requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/server.py ./
COPY frontend /frontend

ENV PYTHONUNBUFFERED=1
ENV FRONTEND_DIR=/frontend
EXPOSE 3100
CMD ["python", "server.py"]
