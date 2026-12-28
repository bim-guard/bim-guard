-- W6: Atomic ISO 19650 CDE transition RPC (state + expected_state guard + lineage + audit)
-- and default role_permissions entry for approve_cde.

INSERT INTO role_permissions (action, organization_id, min_role)
VALUES ('approve_cde', NULL, 'admin')
ON CONFLICT DO NOTHING;

CREATE OR REPLACE FUNCTION transition_cde_state(
    p_entity_type TEXT,
    p_entity_id BIGINT,
    p_expected_state TEXT,
    p_target_state TEXT,
    p_actor_id TEXT,
    p_actor_email TEXT DEFAULT NULL,
    p_approved_by TEXT DEFAULT NULL,
    p_organization_id BIGINT DEFAULT NULL,
    p_metadata JSONB DEFAULT '{}'::jsonb
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
    v_updated_id BIGINT;
BEGIN
    IF p_entity_type = 'project' THEN
        UPDATE projects
        SET
            cde_state = p_target_state,
            cde_approved_by = COALESCE(NULLIF(p_approved_by, ''), cde_approved_by),
            cde_approved_at = CASE WHEN NULLIF(p_approved_by, '') IS NOT NULL THEN v_now ELSE cde_approved_at END,
            updated_at = v_now
        WHERE id = p_entity_id
          AND COALESCE(cde_state, 'WIP') = p_expected_state
        RETURNING id INTO v_updated_id;
    ELSIF p_entity_type = 'document' THEN
        UPDATE documents
        SET
            cde_state = p_target_state,
            updated_at = v_now
        WHERE id = p_entity_id
          AND COALESCE(cde_state, 'WIP') = p_expected_state
        RETURNING id INTO v_updated_id;
    ELSE
        RAISE EXCEPTION 'Unsupported entity_type: %', p_entity_type;
    END IF;

    IF v_updated_id IS NULL THEN
        RAISE EXCEPTION 'CDE state conflict or entity not found (type=% id=% expected=%)',
            p_entity_type, p_entity_id, p_expected_state
            USING ERRCODE = '40001';
    END IF;

    INSERT INTO audit_log (
        occurred_at,
        actor_id,
        actor_email,
        organization_id,
        action,
        resource_type,
        resource_id,
        metadata
    ) VALUES (
        v_now,
        p_actor_id,
        p_actor_email,
        p_organization_id,
        'cde.transition',
        p_entity_type,
        p_entity_id::TEXT,
        p_metadata || jsonb_build_object(
            'from_state', p_expected_state,
            'to_state', p_target_state,
            'approved_by', NULLIF(p_approved_by, '')
        )
    );

    RETURN jsonb_build_object(
        'entity_type', p_entity_type,
        'entity_id', p_entity_id,
        'from_state', p_expected_state,
        'to_state', p_target_state,
        'transitioned_at', v_now
    );
END;
$$;

-- Runs with the owner's rights and trusts its arguments, so only the backend may
-- call it. Supabase otherwise lets anonymous visitors execute new functions.
REVOKE EXECUTE ON FUNCTION transition_cde_state(TEXT, BIGINT, TEXT, TEXT, TEXT, TEXT, TEXT, BIGINT, JSONB)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION transition_cde_state(TEXT, BIGINT, TEXT, TEXT, TEXT, TEXT, TEXT, BIGINT, JSONB)
    TO service_role;
