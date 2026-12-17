FROM eclipse-temurin:23-jdk AS benchbase-builder

RUN apt-get update && apt-get install -y --no-install-recommends git tar && rm -rf /var/lib/apt/lists/*
WORKDIR /build
# Keep the upstream sources in sync with the commit-counting patch.
ARG BENCHBASE_REV=33c00473807ebd49304d114a6d769d2d2b2bbb34
RUN git init . && git fetch --depth 1 https://github.com/cmu-db/benchbase.git "$BENCHBASE_REV" && git checkout FETCH_HEAD \
    && ./mvnw clean package -P postgres -DskipTests \
    && mkdir -p /opt/benchbase \
    && tar -xzf target/benchbase-postgres.tgz -C /opt/benchbase --strip-components=1 \
    && cp src/main/resources/benchmarks/tpcc/ddl-postgres.sql /opt/benchbase/ddl-postgres.sql


FROM python:3.12-slim AS app-base

COPY --from=eclipse-temurin:23-jre /opt/java/openjdk /opt/java/openjdk
ENV JAVA_HOME=/opt/java/openjdk
ENV PATH="${JAVA_HOME}/bin:${PATH}"

RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src/ ./src/
COPY test/ ./test/

RUN pip install --no-cache-dir -e .

COPY --from=benchbase-builder /opt/benchbase /opt/benchbase
ENV BENCHBASE_DIR=/opt/benchbase
ENV TPCC_DDL_PATH=/opt/benchbase/ddl-postgres.sql

RUN sed -i 's/\r$//' src/scripts/*.sh && chmod +x src/scripts/tpcc.sh src/scripts/datablock.sh

CMD ["python", "-B", "src/main.py"]

# Build the measured JAR once. Keep the JDK and Java sources out of the runner.
FROM app-base AS measured-jar
COPY --from=benchbase-builder /opt/java/openjdk /opt/java/openjdk
COPY --from=benchbase-builder /build/src/main/java/com/oltpbenchmark/ src/benchbase-tpcc/src/main/java/com/oltpbenchmark/
RUN TPCC_IN_CONTAINER=1 bash src/scripts/benchbase_commit_samples.sh /tmp/benchbase-commits.jar

FROM app-base AS runner
COPY --from=measured-jar /tmp/benchbase-commits.jar /opt/benchbase/benchbase-commits.jar
ENV TPCC_IN_CONTAINER=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["bash", "src/scripts/experiment.sh"]
CMD ["plan"]

FROM app-base AS app
