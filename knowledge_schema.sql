CREATE TABLE IF NOT EXISTS knowledge_sources (
    source_id CHAR(64) PRIMARY KEY,
    source_file VARCHAR(255) NOT NULL,
    title VARCHAR(255) NOT NULL,
    scope VARCHAR(255) NOT NULL,
    version VARCHAR(100) NOT NULL,
    body MEDIUMTEXT NOT NULL,
    imported_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    source_id CHAR(64) NOT NULL,
    ordinal INT UNSIGNED NOT NULL,
    location VARCHAR(255) NOT NULL,
    excerpt VARCHAR(360) NOT NULL,
    PRIMARY KEY (source_id, ordinal),
    CONSTRAINT fk_knowledge_chunks_source FOREIGN KEY (source_id) REFERENCES knowledge_sources (source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS knowledge_formal_confirmations (
    source_id CHAR(64) PRIMARY KEY,
    confirmed_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    CONSTRAINT fk_formal_confirmation_source FOREIGN KEY (source_id) REFERENCES knowledge_sources (source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
