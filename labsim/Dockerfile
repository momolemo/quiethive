# Labo simulé : switchs PoE (SNMP RFC 3621, CLI SSH Cisco IOS / ProCurve) et contrôleur de bornes (REST).
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends iproute2 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "pysnmp>=7.1" "asyncssh>=2.14" "fastapi>=0.115" "uvicorn>=0.30" "pyyaml>=6" "cryptography>=42"
WORKDIR /labsim
COPY labsim ./labsim
COPY topology.yaml ./
ENV LABSIM_MANAGE_IPS=1 PYTHONUNBUFFERED=1
EXPOSE 8081
CMD ["python", "-m", "labsim.main", "--config", "/labsim/topology.yaml"]
