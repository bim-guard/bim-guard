-- Say whether each model was validated when it was uploaded. If the validation
-- service itself fails, the model is kept but marked, so nobody takes it for checked.
-- 'unknown' covers models attached before this column, or from a repository.
-- The table already has row-level security.
ALTER TABLE public.project_ifc_files
    ADD COLUMN validation_status text DEFAULT 'unknown' NOT NULL,
    ADD CONSTRAINT project_ifc_files_validation_status_check
        CHECK (validation_status IN ('unknown', 'validated', 'not_validated'));

COMMENT ON COLUMN public.project_ifc_files.validation_status IS
    'validated, not_validated (the validation service failed on this file) or unknown (never put through it)';
