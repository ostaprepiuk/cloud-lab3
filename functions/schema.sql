-- Схема реляційного сховища (лабораторна 3, завдання 4).
-- Виконується автоматично функціями при першому підключенні (common.ensure_schema),
-- тут — для документації та ручного запуску.

CREATE TABLE IF NOT EXISTS measurements (
    id           BIGSERIAL PRIMARY KEY,
    sensor_id    VARCHAR(64)  NOT NULL,
    sensor_type  VARCHAR(16)  NOT NULL
                 CHECK (sensor_type IN ('temperature', 'humidity', 'illumination', 'camera')),
    value        DOUBLE PRECISION NOT NULL,   -- нормалізоване значення (°C, %, lux, bytes)
    unit         VARCHAR(16)  NOT NULL,       -- нормалізована одиниця
    raw_value    DOUBLE PRECISION NOT NULL,   -- як надіслав датчик
    raw_unit     VARCHAR(16)  NOT NULL,
    lat          DOUBLE PRECISION NOT NULL,
    lon          DOUBLE PRECISION NOT NULL,
    measured_at  TIMESTAMPTZ  NOT NULL,
    received_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    status       VARCHAR(16)  NOT NULL,       -- ok | out_of_range | anomaly
    delta        DOUBLE PRECISION,            -- відхилення від попереднього показника
    object_key   TEXT,                        -- для камери: ключ об'єкта в S3
    message_id   VARCHAR(64),                 -- id повідомлення SQS (для трасування)
    -- Ідемпотентність: одне вимірювання датчика в один момент часу — один рядок.
    -- Цей самий унікальний B-tree індекс (sensor_id, measured_at) обслуговує
    -- запит історії "датчик + діапазон часу, від нових до старих".
    CONSTRAINT uq_measurements_sensor_time UNIQUE (sensor_id, measured_at)
);
