# The API as Render runs it (native Python 3.12, `pip install -r requirements.txt`, then gunicorn), in a container
# so the load test can cap its CPU and memory to a Render plan's. Local load testing only: see loadtest/README.md.
FROM python:3.12-slim

# iproute2 gives `tc`, used by entrypoint.sh to add the delay between the API and its database.
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# A Windows checkout may have given the script CRLF line endings, which sh refuses.
RUN sed -i 's/\r$//' loadtest/entrypoint.sh

ENTRYPOINT ["sh", "loadtest/entrypoint.sh"]
CMD ["gunicorn", "-c", "gunicorn_conf.py", "app.main:app"]
