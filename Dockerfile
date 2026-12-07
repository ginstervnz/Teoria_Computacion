FROM python:3.11-slim

# Install Graphviz system binary required by Streamlit graphviz_chart
RUN apt-get update && apt-get install -y --no-install-recommends \
    graphviz \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy repository root as the `unified_engine` Python package
COPY . /app/unified_engine

EXPOSE 8501

CMD ["streamlit", "run", "unified_engine/interfaces/ui.py", "--server.port=8501", "--server.address=0.0.0.0"]
