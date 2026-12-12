# NetGuard in a container.
#   docker build -t netguard .
#   docker run --rm -p 8000:8000 --env-file .env netguard                      (simulator backend)
#   docker run --rm -p 8000:8000 --env-file .env --privileged netguard \
#          python run.py --host 0.0.0.0 --no-browser --backend real           (real Linux-namespace network)
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      iproute2 iptables iputils-ping traceroute dnsutils curl dnsmasq-base iperf3 procps \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8000
CMD ["python", "run.py", "--host", "0.0.0.0", "--no-browser"]
