ARG LIGHTCURVEDB_SOURCE=upstream-lightcurvedb
FROM scratch AS upstream-lightcurvedb
ADD https://github.com/simonsobs/lightcurvedb.git /

FROM ${LIGHTCURVEDB_SOURCE} AS lightcurvedb-source

FROM python:3.13

COPY ./launch.sh launch.sh

RUN pip install setuptools wheel build

RUN git clone https://github.com/simonsobs/soauth /soauth
WORKDIR /soauth
RUN python3 -m pip install .

WORKDIR /lightcurvedb
COPY --from=lightcurvedb-source /pyproject.toml .
COPY --from=lightcurvedb-source /lightcurvedb ./lightcurvedb
COPY --from=lightcurvedb-source /socat ./socat
COPY --from=lightcurvedb-source /mapcat ./mapcat
RUN python3 -m pip install ".[source-tools]"

RUN mkdir /app
COPY pyproject.toml /app
COPY lightgest/ /app/lightgest/
COPY lightserve/ /app/lightserve/
WORKDIR /app
RUN pip install .[telemetry]

WORKDIR /

CMD ["bash", "launch.sh"]
