CREATE TABLE IF NOT EXISTS call_record (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    call_uuid VARCHAR(128),
    call_source VARCHAR(32) NULL,
    claim_generation INT NULL,
    organization_id VARCHAR(40) NULL,
    tenant_id VARCHAR(40) NULL,
    robot_app_id VARCHAR(40) NULL,
    attribution_status VARCHAR(32) NOT NULL DEFAULT 'unassigned',
    bot_mode VARCHAR(32),
    robot_code VARCHAR(128),
    robot_version_id VARCHAR(128) NULL,
    task_duration_sec DOUBLE,
    task_start_time BIGINT,
    task_end_time BIGINT,
    is_voicemail VARCHAR(16),
    technical_config TEXT,
    asr_cost DOUBLE,
    llm_cost DOUBLE,
    tts_cost DOUBLE,
    total_cost DOUBLE,
    asr_model_name TEXT,
    asr_param_config TEXT,
    asr_ttfb_list TEXT,
    asr_total_transcribed_chars DOUBLE,
    asr_total_audio_duration DOUBLE,
    asr_reconnect_count INT,
    asr_connection_requests INT,
    llm_model_name TEXT,
    llm_retry_count INT,
    llm_dialogue_turns INT,
    llm_ttfb_list TEXT,
    llm_total_generated_chars DOUBLE,
    llm_prompt_tokens INT,
    llm_completion_tokens INT,
    llm_cache_read_tokens INT,
    tts_model_name TEXT,
    tts_param_config TEXT,
    tts_ttfb_list TEXT,
    tts_total_output_duration DOUBLE,
    tts_total_chars DOUBLE,
    tts_reconnect_count INT,
    tts_connection_requests INT,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_call_record_call_uuid (call_uuid),
    INDEX idx_call_record_start_id (task_start_time, id),
    INDEX idx_call_record_source_start (call_source, task_start_time, id),
    INDEX idx_call_record_tenant_start (organization_id, tenant_id, task_start_time, id),
    INDEX idx_call_record_robot_app (tenant_id, robot_app_id),
    CONSTRAINT ck_call_record_attribution CHECK (
        (attribution_status = 'attributed'
            AND organization_id IS NOT NULL AND tenant_id IS NOT NULL AND robot_app_id IS NOT NULL)
        OR (attribution_status IN ('unassigned', 'legacy_unassigned')
            AND organization_id IS NULL AND tenant_id IS NULL AND robot_app_id IS NULL)
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS call_transcript (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    call_uuid VARCHAR(128),
    language VARCHAR(32),
    messages_json LONGTEXT NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_call_transcript_call_uuid (call_uuid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS call_analysis (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    call_uuid VARCHAR(128),
    analysis_type VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL,
    schema_version VARCHAR(32),
    analyzer_version VARCHAR(64),
    model_name VARCHAR(128),
    result_json LONGTEXT,
    error_message TEXT,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_call_analysis_call_type_time (call_uuid, analysis_type, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
