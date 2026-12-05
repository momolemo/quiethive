# Image unique de l'application : web, worker et commandes d'administration.
FROM python:3.13-slim AS build
WORKDIR /src
COPY pyproject.toml alembic.ini ./
COPY src ./src
RUN pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin quiethive
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels
USER quiethive
WORKDIR /home/quiethive
EXPOSE 8000 9100
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import sys,urllib.request;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/sante',timeout=4).status==200 else 1)" || exit 1
ENTRYPOINT ["quiethive"]
CMD ["web"]
