FROM python:3.12-slim
WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir numpy pandas scipy websocket-client yfinance
ENV PORT=7860 PYTHONUNBUFFERED=1
EXPOSE 7860
CMD ["python", "-m", "spreadgrid", "perp", "--serve", "--port", "7860"]
