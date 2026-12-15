CREATE DATABASE IF NOT EXISTS thesis_agent CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE TABLE IF NOT EXISTS thesis_agent.review_runs (
    review_id VARCHAR(48) PRIMARY KEY,
    project_id VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin NULL,
    review_date DATE NOT NULL,
    review_status VARCHAR(24) NOT NULL,
    materials JSON NOT NULL,
    result JSON NOT NULL,
    report_path TEXT NOT NULL,
    trace_path TEXT NOT NULL,
    saved_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    INDEX ix_review_saved_at (saved_at, review_id),
    INDEX ix_review_project (project_id, saved_at, review_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
