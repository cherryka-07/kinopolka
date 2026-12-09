FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py collect.py catalogs.py integrate.py schema.sql ./
COPY static ./static
EXPOSE 8000
ENTRYPOINT ["python"]
CMD ["app.py", "--host", "0.0.0.0"]
