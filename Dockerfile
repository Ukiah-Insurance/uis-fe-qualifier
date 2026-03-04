FROM --platform=linux/amd64 python:3.13

# Environment settings
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

ARG UID=10001

ARG OPENAI_API_KEY
ENV OPENAI_API_KEY=$OPENAI_API_KEY


# Create non-root user
RUN adduser --disabled-password --gecos "" --home "/home/appuser" --shell "/sbin/nologin" --uid "${UID}" appuser

# Install dependencies
RUN apt-get update && \
    apt-get install -y gcc g++  python3-dev build-essential cmake  pkg-config && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /home/appuser

# Copy files but exclude .env file
COPY --chown=appuser:appuser . .
RUN rm -f /home/appuser/.env

# Set environment to production
ENV ENVIRONMENT=production
#ENV SILENCE_THRESHOLD=15
# Switch to non-root user
USER appuser

# Install Python dependencies
RUN python -m pip install --user --no-cache-dir -r requirements.txt
#RUN python qual_agent.py download-files

# Set entry point
#ENTRYPOINT ["python", "qual_agent.py"]
#CMD ["dev"]

# Run download + bot at runtime
CMD ["bash", "-c", "python qual_agent.py download-files && python qual_agent.py dev"]
