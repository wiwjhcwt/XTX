-- Add structured analysis details alongside existing review snapshots.
USE thesis_agent;

CREATE TABLE IF NOT EXISTS review_materials (
    review_id VARCHAR(48) NOT NULL,
    document_id VARCHAR(255) COLLATE utf8mb4_0900_bin NOT NULL,
    material_type VARCHAR(24) NOT NULL,
    role VARCHAR(32) NOT NULL,
    source_name VARCHAR(255) NOT NULL,
    original_path TEXT NULL,
    metadata JSON NOT NULL,
    PRIMARY KEY (review_id, document_id),
    CONSTRAINT review_material_run_fk FOREIGN KEY (review_id) REFERENCES review_runs (review_id),
    CONSTRAINT review_material_type_ck CHECK (material_type IN ('document', 'chat_screenshot', 'code_zip'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS review_findings (
    review_id VARCHAR(48) NOT NULL,
    finding_number INT UNSIGNED NOT NULL,
    finding_type VARCHAR(32) NOT NULL,
    check_id VARCHAR(48) NULL,
    status VARCHAR(24) NULL,
    title TEXT NULL,
    detail JSON NOT NULL,
    PRIMARY KEY (review_id, finding_number),
    CONSTRAINT review_finding_run_fk FOREIGN KEY (review_id) REFERENCES review_runs (review_id),
    CONSTRAINT review_finding_type_ck CHECK (finding_type IN (
        'content_check', 'reported_finding', 'mentor_guidance', 'student_feedback',
        'technical_issue', 'artifact_evidence', 'needs_verification'
    ))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS review_evidence (
    review_id VARCHAR(48) NOT NULL,
    finding_number INT UNSIGNED NOT NULL,
    evidence_number INT UNSIGNED NOT NULL,
    source_type VARCHAR(24) NOT NULL,
    document_id VARCHAR(255) COLLATE utf8mb4_0900_bin NULL,
    source JSON NOT NULL,
    PRIMARY KEY (review_id, finding_number, evidence_number),
    CONSTRAINT review_evidence_finding_fk FOREIGN KEY (review_id, finding_number)
        REFERENCES review_findings (review_id, finding_number),
    CONSTRAINT review_evidence_material_fk FOREIGN KEY (review_id, document_id)
        REFERENCES review_materials (review_id, document_id),
    CONSTRAINT review_evidence_source_ck CHECK (
        (source_type = 'material' AND document_id IS NOT NULL)
        OR (source_type = 'knowledge' AND document_id IS NULL)
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
