FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir pypdf python-docx

COPY . .

ENV PORT=5050
ENV FREEUPLY_HOST=0.0.0.0
ENV FREEUPLY_DB_DIR=/data
RUN mkdir -p /data

EXPOSE 5050

CMD ["python3", "server.py"]
