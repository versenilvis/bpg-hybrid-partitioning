FROM eclipse-temurin:23-jdk AS benchbase-builder

RUN apt-get update && apt-get install -y --no-install-recommends git tar && rm -rf /var/lib/apt/lists/*
WORKDIR /build
RUN git clone --depth 1 https://github.com/cmu-db/benchbase.git . \
    && ./mvnw clean package -P postgres -DskipTests \
    && mkdir -p /opt/benchbase \
    && tar -xzf target/benchbase-postgres.tgz -C /opt/benchbase --strip-components=1 \
    && cp src/main/resources/benchmarks/tpcc/ddl-postgres.sql /opt/benchbase/ddl-postgres.sql


FROM python:3.12-slim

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

RUN chmod +x src/scripts/tpcc.sh src/scripts/datablock.sh

CMD ["python", "-B", "src/main.py"]
