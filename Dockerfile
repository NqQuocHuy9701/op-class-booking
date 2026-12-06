FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 BOOKING_HOST=0.0.0.0 PORT=8080
RUN pip install --no-cache-dir "openpyxl>=3.1,<4"
COPY server.py supabase_db.py booking_export.py ./
COPY dist/ dist/
USER 65532:65532
EXPOSE 8080
CMD ["python", "-u", "server.py"]
