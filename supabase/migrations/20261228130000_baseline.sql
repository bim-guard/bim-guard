-- The whole public schema, and the rows every install needs.
-- Made by scripts/squash_migrations.sh from the dev database. Later migrations build on it.

--
-- PostgreSQL database dump
--


-- Dumped from database version 17.6
-- Dumped by pg_dump version 17.6

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: public; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA IF NOT EXISTS public;


--
-- Name: SCHEMA public; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA public IS 'standard public schema';


--
-- Name: allocate_model_enhancement_version(bigint); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.allocate_model_enhancement_version(target_project_id bigint) RETURNS bigint
    LANGUAGE plpgsql
    SET search_path TO ''
    AS $$
declare
	allocated_version bigint;
begin
	insert into public.model_enhancement_version_counters (project_id, next_version)
	values (
		target_project_id,
		(
			select coalesce(max(lineage.version), 0) + 2
			from public.model_enhancement_lineage as lineage
			where lineage.project_id = target_project_id
		)
	)
	on conflict (project_id) do update
	set next_version = public.model_enhancement_version_counters.next_version + 1
	returning next_version - 1 into allocated_version;

	return allocated_version;
end;
$$;


--
-- Name: default_organization_id(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.default_organization_id() RETURNS bigint
    LANGUAGE sql STABLE
    SET search_path TO 'public'
    AS $$
	select id from public.organizations where slug = 'default' limit 1;
$$;


--
-- Name: prevent_published_cde_mutation(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.prevent_published_cde_mutation() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public'
    AS $$
BEGIN
    IF OLD.cde_state IN ('PUBLISHED', 'ARCHIVED') THEN
        -- Allow state transition from PUBLISHED/ARCHIVED if explicitly archiving or updating state,
        -- but block payload/attribute mutations on finalized records.
        IF NEW.cde_state = OLD.cde_state AND (
            NEW.name IS DISTINCT FROM OLD.name OR
            NEW.ifc_file_path IS DISTINCT FROM OLD.ifc_file_path OR
            NEW.revision_code IS DISTINCT FROM OLD.revision_code
        ) THEN
            RAISE EXCEPTION 'Cannot modify % project record in state %', OLD.id, OLD.cde_state;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: prevent_published_cde_mutation_generic(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.prevent_published_cde_mutation_generic() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public'
    AS $$
DECLARE
    old_row jsonb;
    new_row jsonb;
BEGIN
    IF OLD.cde_state IN ('PUBLISHED', 'ARCHIVED') AND NEW.cde_state = OLD.cde_state THEN
        old_row := to_jsonb(OLD) - 'updated_at' - 'cde_approved_by' - 'cde_approved_at';
        new_row := to_jsonb(NEW) - 'updated_at' - 'cde_approved_by' - 'cde_approved_at';
        IF old_row IS DISTINCT FROM new_row THEN
            RAISE EXCEPTION 'Cannot modify record % in state %', OLD.id, OLD.cde_state;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: transition_cde_state(text, bigint, text, text, text, text, text, bigint, jsonb); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.transition_cde_state(p_entity_type text, p_entity_id bigint, p_expected_state text, p_target_state text, p_actor_id text, p_actor_email text DEFAULT NULL::text, p_approved_by text DEFAULT NULL::text, p_organization_id bigint DEFAULT NULL::bigint, p_metadata jsonb DEFAULT '{}'::jsonb) RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path TO 'public'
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
            USING ERRCODE = 'PT409';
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


SET default_table_access_method = heap;

--
-- Name: analysis_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.analysis_runs (
    id bigint NOT NULL,
    run_key text NOT NULL,
    project_id bigint NOT NULL,
    model_digest text DEFAULT ''::text NOT NULL,
    rule_digest text DEFAULT ''::text NOT NULL,
    core_version text DEFAULT ''::text NOT NULL,
    state text DEFAULT 'queued'::text NOT NULL,
    attempt integer DEFAULT 1 NOT NULL,
    requested_by text DEFAULT ''::text NOT NULL,
    job_id text DEFAULT ''::text NOT NULL,
    error text,
    issue_count integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone
);


--
-- Name: analysis_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.analysis_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: analysis_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.analysis_runs_id_seq OWNED BY public.analysis_runs.id;


--
-- Name: app_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.app_settings (
    key text NOT NULL,
    value text DEFAULT ''::text NOT NULL,
    value_type text DEFAULT 'string'::text NOT NULL,
    scope text DEFAULT 'runtime'::text NOT NULL,
    is_secret integer DEFAULT 0 NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    updated_at text DEFAULT ''::text NOT NULL
);


--
-- Name: audit_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_log (
    id bigint NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    actor_id text NOT NULL,
    actor_email text,
    organization_id bigint,
    action text NOT NULL,
    resource_type text NOT NULL,
    resource_id text,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: audit_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.audit_log ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.audit_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: bcf_comments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bcf_comments (
    guid text NOT NULL,
    topic_guid text NOT NULL,
    comment_date text DEFAULT ''::text NOT NULL,
    author text DEFAULT ''::text NOT NULL,
    comment text DEFAULT ''::text NOT NULL,
    modified_date text,
    modified_author text,
    viewpoint_guid text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: bcf_topics; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bcf_topics (
    guid text NOT NULL,
    project_id text NOT NULL,
    topic_type text DEFAULT 'Issue'::text NOT NULL,
    topic_status text DEFAULT 'Open'::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    priority text DEFAULT 'Normal'::text NOT NULL,
    topic_index integer DEFAULT 1 NOT NULL,
    creation_date text DEFAULT ''::text NOT NULL,
    creation_author text DEFAULT ''::text NOT NULL,
    modified_date text,
    modified_author text,
    assigned_to text,
    description text,
    due_date text,
    labels jsonb DEFAULT '[]'::jsonb NOT NULL,
    stage text,
    component_guids jsonb DEFAULT '[]'::jsonb NOT NULL,
    project_code text,
    originator text,
    suitability_code text,
    revision_code text,
    cde_state text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: bcf_viewpoints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.bcf_viewpoints (
    guid text NOT NULL,
    topic_guid text NOT NULL,
    viewpoint_index integer DEFAULT 0 NOT NULL,
    perspective_camera jsonb,
    orthogonal_camera jsonb,
    lines jsonb DEFAULT '[]'::jsonb NOT NULL,
    clipping_planes jsonb DEFAULT '[]'::jsonb NOT NULL,
    components jsonb DEFAULT '{}'::jsonb NOT NULL,
    snapshot_base64 text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: chat_conversations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_conversations (
    id text DEFAULT (gen_random_uuid())::text NOT NULL,
    project_id bigint NOT NULL,
    user_id uuid,
    title text DEFAULT 'New Conversation'::text NOT NULL,
    scope text DEFAULT 'hybrid'::text NOT NULL,
    document_id bigint,
    element_class text,
    is_pinned boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: chat_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_messages (
    id text NOT NULL,
    conversation_id text NOT NULL,
    role text NOT NULL,
    content text DEFAULT ''::text NOT NULL,
    citations jsonb DEFAULT '[]'::jsonb NOT NULL,
    reasoning_steps jsonb DEFAULT '[]'::jsonb NOT NULL,
    tool_calls jsonb DEFAULT '[]'::jsonb NOT NULL,
    cypher_queries jsonb DEFAULT '[]'::jsonb NOT NULL,
    "timestamp" text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT chat_messages_role_check CHECK ((role = ANY (ARRAY['user'::text, 'assistant'::text, 'system'::text])))
);


--
-- Name: document_pages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_pages (
    id bigint NOT NULL,
    document_id bigint NOT NULL,
    page_number integer NOT NULL,
    text text DEFAULT ''::text NOT NULL,
    char_count integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE document_pages; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.document_pages IS 'Page-tagged raw text per document, captured at extraction time for document-viewer page navigation and rule-to-source annotation';


--
-- Name: COLUMN document_pages.document_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.document_pages.document_id IS 'Foreign key to public.documents.id';


--
-- Name: COLUMN document_pages.page_number; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.document_pages.page_number IS '1-based source page number';


--
-- Name: COLUMN document_pages.text; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.document_pages.text IS 'Raw extracted text for this page';


--
-- Name: document_pages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.document_pages ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.document_pages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.documents (
    id bigint NOT NULL,
    md5_hash text DEFAULT ''::text NOT NULL,
    filename text DEFAULT ''::text NOT NULL,
    file_path text DEFAULT ''::text NOT NULL,
    upload_date text DEFAULT ''::text NOT NULL,
    doc_type text DEFAULT 'Specification'::text NOT NULL,
    project_code text DEFAULT ''::text NOT NULL,
    originator text DEFAULT ''::text NOT NULL,
    volume_system text DEFAULT ''::text NOT NULL,
    level text DEFAULT ''::text NOT NULL,
    type text DEFAULT ''::text NOT NULL,
    role text DEFAULT ''::text NOT NULL,
    number text DEFAULT ''::text NOT NULL,
    suitability_code text DEFAULT 'S0'::text NOT NULL,
    revision_code text DEFAULT 'P01.01'::text NOT NULL,
    cde_state text DEFAULT 'WIP'::text NOT NULL,
    doclang_storage_path text,
    doclang_xml text DEFAULT ''::text NOT NULL,
    doclang_archive_path text,
    char_count integer DEFAULT 0 NOT NULL,
    text_preview text DEFAULT ''::text NOT NULL,
    element_bboxes jsonb DEFAULT '[]'::jsonb NOT NULL,
    toc_tree jsonb,
    CONSTRAINT documents_cde_state_check CHECK ((cde_state = ANY (ARRAY['WIP'::text, 'SHARED'::text, 'PUBLISHED'::text, 'ARCHIVED'::text]))),
    CONSTRAINT documents_doc_type_check CHECK ((doc_type = ANY (ARRAY['Specification'::text, 'Code'::text, 'Manual'::text, 'Standard'::text, 'Drawing'::text, 'Schedule'::text, 'O&M Manual'::text, 'Warranty'::text, 'Assessment'::text, 'Report'::text, 'RFI Log'::text, 'Other'::text]))),
    CONSTRAINT documents_revision_code_check CHECK ((revision_code ~* '^(P[0-9]{2}(\.[0-9]{2})?|C[0-9]{2}|D[0-9]{2})$'::text)),
    CONSTRAINT documents_suitability_code_check CHECK ((suitability_code = ANY (ARRAY['S0'::text, 'S1'::text, 'S2'::text, 'S3'::text, 'S4'::text, 'S5'::text, 'S6'::text, 'S7'::text, 'A1'::text, 'A2'::text, 'A3'::text, 'A4'::text, 'B1'::text, 'B2'::text, 'B3'::text, 'B4'::text, 'CR'::text])))
);


--
-- Name: COLUMN documents.doc_type; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.doc_type IS 'Document classification type: Code, Specification, Manual, Standard, Drawing, Schedule, Assessment, Report, Other';


--
-- Name: COLUMN documents.project_code; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.project_code IS 'ISO 19650 Project Code string';


--
-- Name: COLUMN documents.originator; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.originator IS 'ISO 19650 Originator / Authoring organization code';


--
-- Name: COLUMN documents.suitability_code; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.suitability_code IS 'ISO 19650 Suitability Code (S0-S4, A1-A4, B1-B4)';


--
-- Name: COLUMN documents.revision_code; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.revision_code IS 'ISO 19650 Revision Code (e.g. P01.01, C01)';


--
-- Name: COLUMN documents.cde_state; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.cde_state IS 'CDE Workflow State: WIP, SHARED, PUBLISHED, ARCHIVED';


--
-- Name: COLUMN documents.doclang_storage_path; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.doclang_storage_path IS 'Storage URI (sb://bucket/doclang/...) for offloaded DocLang XML or .dclx archives';


--
-- Name: COLUMN documents.doclang_xml; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.doclang_xml IS 'Canonical DocLang XML export (including OTSL table definitions) produced by Docling extraction';


--
-- Name: COLUMN documents.doclang_archive_path; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.doclang_archive_path IS 'Storage URI (sb://bucket/doclang/...) for pre-generated DocLang .dclx zip archives';


--
-- Name: COLUMN documents.element_bboxes; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.element_bboxes IS 'Per-element bbox records aligned to <custom><bg_element_id value="..."/></custom> ids injected into doclang_xml at extraction time: [{element_id, kind, page_number, bbox, order}, ...]. Empty for documents whose DocLang XML predates this feature or came from a raw .dclg/.dclx import.';


--
-- Name: COLUMN documents.toc_tree; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.documents.toc_tree IS 'Cached Smart Table of Contents (TOC) tree and metadata';


--
-- Name: documents_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.documents ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.documents_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: evaluation_findings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.evaluation_findings (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    ifc_file_id bigint,
    rule_id bigint,
    rule_snapshot jsonb NOT NULL,
    element_global_id text NOT NULL,
    element_name text,
    storey text,
    space text,
    bimguard_verdict text NOT NULL,
    bimguard_reason text,
    captured_by_email text,
    captured_at timestamp with time zone DEFAULT now() NOT NULL,
    human_verdict text,
    reviewer_email text,
    reviewed_at timestamp with time zone,
    review_notes text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT evaluation_findings_bimguard_verdict_check CHECK ((bimguard_verdict = ANY (ARRAY['PASS'::text, 'FAIL'::text, 'MISSING'::text, 'WAIVED'::text, 'NOT_APPLICABLE'::text]))),
    CONSTRAINT evaluation_findings_human_verdict_check CHECK ((human_verdict = ANY (ARRAY['PASS'::text, 'FAIL'::text, 'NOT_APPLICABLE'::text, 'INDETERMINATE'::text])))
);


--
-- Name: TABLE evaluation_findings; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.evaluation_findings IS 'Human-validated ground truth for BIM-Guard PASS/FAIL verdicts, scored externally by bim-guard-evaluation';


--
-- Name: COLUMN evaluation_findings.rule_snapshot; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.evaluation_findings.rule_snapshot IS 'Frozen copy of the rule fields graded at capture time (reference, operator, check_value/value_min/value_max, property_set/property_name, target_ifc_class, severity, unit, mechanism); public.rules has no version history';


--
-- Name: COLUMN evaluation_findings.bimguard_verdict; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.evaluation_findings.bimguard_verdict IS 'BIM-Guard''s own verdict at capture time, same vocabulary as ComplianceComparator._entry() status values';


--
-- Name: COLUMN evaluation_findings.human_verdict; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.evaluation_findings.human_verdict IS 'Reviewer-confirmed correct verdict; NULL until reviewed. INDETERMINATE means the IFC lacked enough information to judge';


--
-- Name: evaluation_findings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.evaluation_findings ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.evaluation_findings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: github_repositories; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.github_repositories (
    id bigint NOT NULL,
    name text NOT NULL,
    owner text NOT NULL,
    url text NOT NULL,
    branch text DEFAULT 'main'::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id bigint NOT NULL
);


--
-- Name: github_repositories_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.github_repositories ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.github_repositories_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: group_project_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.group_project_grants (
    id bigint NOT NULL,
    group_id bigint NOT NULL,
    project_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: group_project_grants_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.group_project_grants ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.group_project_grants_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: groups; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.groups (
    id bigint NOT NULL,
    organization_id bigint NOT NULL,
    name text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: groups_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.groups ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.groups_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: llm_calls; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.llm_calls (
    id bigint NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id bigint,
    project_id bigint,
    run_key text,
    context text NOT NULL,
    provider text,
    model text NOT NULL,
    input jsonb DEFAULT '[]'::jsonb NOT NULL,
    output text,
    status text DEFAULT 'success'::text NOT NULL,
    error text,
    input_tokens integer,
    output_tokens integer,
    total_tokens integer,
    cost numeric,
    latency_ms integer,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: llm_calls_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.llm_calls ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.llm_calls_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: llm_provider_instances; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.llm_provider_instances (
    id bigint NOT NULL,
    organization_id bigint NOT NULL,
    name text NOT NULL,
    kind text NOT NULL,
    api_key text DEFAULT ''::text NOT NULL,
    api_base text DEFAULT ''::text NOT NULL,
    is_default boolean DEFAULT false NOT NULL,
    is_enabled boolean DEFAULT true NOT NULL,
    notes text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: llm_provider_instances_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.llm_provider_instances ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.llm_provider_instances_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: llm_task_model_assignments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.llm_task_model_assignments (
    id bigint NOT NULL,
    organization_id bigint NOT NULL,
    task_key text NOT NULL,
    provider_instance_id bigint NOT NULL,
    model_id text NOT NULL,
    model_name text NOT NULL,
    context_length integer,
    input_price_per_million numeric,
    output_price_per_million numeric,
    is_default boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: llm_task_model_assignments_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.llm_task_model_assignments ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.llm_task_model_assignments_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: memberships; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.memberships (
    id bigint NOT NULL,
    organization_id bigint NOT NULL,
    user_id uuid NOT NULL,
    role text DEFAULT 'member'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    group_id bigint,
    CONSTRAINT memberships_role_check CHECK ((role = ANY (ARRAY['owner'::text, 'admin'::text, 'member'::text])))
);


--
-- Name: memberships_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.memberships ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.memberships_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: model_enhancement_lineage; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.model_enhancement_lineage (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    source_reference text NOT NULL,
    output_reference text NOT NULL,
    version bigint NOT NULL,
    summary jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    source_version bigint DEFAULT 0 NOT NULL,
    source_sha256 text,
    ifc_file_id bigint,
    CONSTRAINT model_enhancement_lineage_distinct_artifacts_check CHECK ((source_reference <> output_reference)),
    CONSTRAINT model_enhancement_lineage_source_sha256_format_check CHECK (((source_sha256 IS NULL) OR (source_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT model_enhancement_lineage_source_version_check CHECK ((source_version >= 0)),
    CONSTRAINT model_enhancement_lineage_version_check CHECK ((version > 0))
);


--
-- Name: model_enhancement_lineage_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.model_enhancement_lineage ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.model_enhancement_lineage_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: model_enhancement_version_counters; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.model_enhancement_version_counters (
    project_id bigint NOT NULL,
    next_version bigint NOT NULL,
    CONSTRAINT model_enhancement_version_counters_next_version_check CHECK ((next_version > 0))
);


--
-- Name: organization_document_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organization_document_grants (
    id bigint NOT NULL,
    organization_id bigint NOT NULL,
    document_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: organization_document_grants_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.organization_document_grants ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.organization_document_grants_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: organization_invites; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organization_invites (
    id bigint NOT NULL,
    organization_id bigint NOT NULL,
    email text NOT NULL,
    role text DEFAULT 'member'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    accepted_at timestamp with time zone,
    CONSTRAINT organization_invites_role_check CHECK ((role = ANY (ARRAY['owner'::text, 'admin'::text, 'member'::text])))
);


--
-- Name: organization_invites_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.organization_invites ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.organization_invites_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: organization_project_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organization_project_grants (
    id bigint NOT NULL,
    organization_id bigint NOT NULL,
    project_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: organization_project_grants_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.organization_project_grants ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.organization_project_grants_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: organization_ruleset_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organization_ruleset_grants (
    id bigint NOT NULL,
    organization_id bigint NOT NULL,
    ruleset_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: organization_ruleset_grants_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.organization_ruleset_grants ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.organization_ruleset_grants_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: organizations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organizations (
    id bigint NOT NULL,
    name text NOT NULL,
    slug text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    org_code character varying(6) DEFAULT ''::character varying NOT NULL
);


--
-- Name: organizations_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.organizations ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.organizations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: parsing_engine_instances; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.parsing_engine_instances (
    id bigint NOT NULL,
    name text NOT NULL,
    kind text NOT NULL,
    api_url text NOT NULL,
    api_key text DEFAULT ''::text NOT NULL,
    strategy text DEFAULT 'auto'::text NOT NULL,
    is_default boolean DEFAULT false NOT NULL,
    is_enabled boolean DEFAULT true NOT NULL,
    notes text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id bigint
);


--
-- Name: profiles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.profiles (
    id uuid NOT NULL,
    full_name text DEFAULT ''::text NOT NULL,
    avatar_url text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    default_organization_id bigint,
    preferences jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    is_superadmin boolean DEFAULT false NOT NULL,
    email text
);


--
-- Name: project_document_bindings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_document_bindings (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    document_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: project_document_bindings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.project_document_bindings ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.project_document_bindings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: project_ifc_files; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_ifc_files (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    file_path text NOT NULL,
    file_name text DEFAULT ''::text NOT NULL,
    is_primary boolean DEFAULT false NOT NULL,
    role text DEFAULT 'context'::text NOT NULL,
    uploaded_at timestamp with time zone DEFAULT now() NOT NULL,
    project_code text DEFAULT ''::text NOT NULL,
    originator text DEFAULT ''::text NOT NULL,
    volume_system text DEFAULT ''::text NOT NULL,
    level text DEFAULT ''::text NOT NULL,
    type text DEFAULT ''::text NOT NULL,
    number text DEFAULT ''::text NOT NULL,
    suitability_code text DEFAULT 'S0'::text NOT NULL,
    revision_code text DEFAULT 'P01.01'::text NOT NULL,
    cde_state text DEFAULT 'WIP'::text NOT NULL,
    cde_approved_by text DEFAULT ''::text NOT NULL,
    cde_approved_at timestamp with time zone,
    ifc_schema text DEFAULT ''::text NOT NULL,
    authoring_application text DEFAULT ''::text NOT NULL,
    storey_count integer,
    element_count integer,
    discipline_summary jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT project_ifc_files_cde_state_check CHECK ((cde_state = ANY (ARRAY['WIP'::text, 'SHARED'::text, 'PUBLISHED'::text, 'ARCHIVED'::text]))),
    CONSTRAINT project_ifc_files_revision_code_check CHECK ((revision_code ~* '^(P[0-9]{2}(\.[0-9]{2})?|C[0-9]{2}|D[0-9]{2})$'::text)),
    CONSTRAINT project_ifc_files_suitability_code_check CHECK ((suitability_code = ANY (ARRAY['S0'::text, 'S1'::text, 'S2'::text, 'S3'::text, 'S4'::text, 'S5'::text, 'S6'::text, 'S7'::text, 'A1'::text, 'A2'::text, 'A3'::text, 'A4'::text, 'B1'::text, 'B2'::text, 'B3'::text, 'B4'::text, 'CR'::text])))
);


--
-- Name: TABLE project_ifc_files; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.project_ifc_files IS 'IFC models attached to a project; one row per file, at most one primary';


--
-- Name: COLUMN project_ifc_files.project_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.project_id IS 'Foreign key to public.projects.id (BIGINT); rows die with the project';


--
-- Name: COLUMN project_ifc_files.file_path; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.file_path IS 'ObjectStorage reference, e.g. sb://bucket/uploads/ifc/<uuid>_model.ifc';


--
-- Name: COLUMN project_ifc_files.file_name; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.file_name IS 'Basename of the stored reference, for display';


--
-- Name: COLUMN project_ifc_files.is_primary; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.is_primary IS 'The model an analysis run starts from; at most one per project';


--
-- Name: COLUMN project_ifc_files.role; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.role IS 'Discipline this model carries: primary, structural, architectural, context, ...';


--
-- Name: COLUMN project_ifc_files.ifc_schema; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.ifc_schema IS 'IFC schema version read from the model header, e.g. IFC4, IFC2X3; blank if extraction failed';


--
-- Name: COLUMN project_ifc_files.authoring_application; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.authoring_application IS 'IfcApplication.ApplicationFullName + Version from the model that produced this file; blank if absent or unreadable';


--
-- Name: COLUMN project_ifc_files.storey_count; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.storey_count IS 'Count of IfcBuildingStorey entities; NULL if extraction failed rather than the model genuinely having none';


--
-- Name: COLUMN project_ifc_files.element_count; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.element_count IS 'Count of IfcElement occurrences; NULL if extraction failed rather than the model genuinely having none';


--
-- Name: COLUMN project_ifc_files.discipline_summary; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.project_ifc_files.discipline_summary IS 'Heuristic element-count breakdown by discipline (architectural/structural/mep/other), keyed by category name';


--
-- Name: project_ifc_files_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.project_ifc_files ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.project_ifc_files_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: project_ruleset_bindings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_ruleset_bindings (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    ruleset_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: project_ruleset_bindings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.project_ruleset_bindings ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.project_ruleset_bindings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: projects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.projects (
    id bigint NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'Draft'::text NOT NULL,
    ifc_file_path text DEFAULT ''::text NOT NULL,
    ifc_md5_hash text DEFAULT ''::text NOT NULL,
    created_at text DEFAULT ''::text NOT NULL,
    updated_at text DEFAULT ''::text NOT NULL,
    country text DEFAULT 'UK'::text NOT NULL,
    analysis_type text DEFAULT 'Arch'::text NOT NULL,
    project_code character varying(6) DEFAULT ''::text NOT NULL,
    originator text DEFAULT ''::text NOT NULL,
    volume_system text DEFAULT ''::text NOT NULL,
    level text DEFAULT ''::text NOT NULL,
    type text DEFAULT ''::text NOT NULL,
    role text DEFAULT ''::text NOT NULL,
    number text DEFAULT ''::text NOT NULL,
    suitability_code text DEFAULT 'S0'::text NOT NULL,
    revision_code text DEFAULT 'P01.01'::text NOT NULL,
    cde_state text DEFAULT 'WIP'::text NOT NULL,
    cde_approved_by text DEFAULT ''::text NOT NULL,
    cde_approved_at timestamp with time zone,
    classification_standard text,
    organization_id bigint DEFAULT public.default_organization_id() NOT NULL,
    short_name character varying(24) DEFAULT ''::character varying NOT NULL,
    client_name text DEFAULT ''::text NOT NULL,
    CONSTRAINT projects_cde_state_check CHECK ((cde_state = ANY (ARRAY['WIP'::text, 'SHARED'::text, 'PUBLISHED'::text, 'ARCHIVED'::text]))),
    CONSTRAINT projects_revision_code_check CHECK ((revision_code ~* '^(P[0-9]{2}(\.[0-9]{2})?|C[0-9]{2}|D[0-9]{2})$'::text)),
    CONSTRAINT projects_suitability_code_check CHECK ((suitability_code = ANY (ARRAY['S0'::text, 'S1'::text, 'S2'::text, 'S3'::text, 'S4'::text, 'S5'::text, 'S6'::text, 'S7'::text, 'A1'::text, 'A2'::text, 'A3'::text, 'A4'::text, 'B1'::text, 'B2'::text, 'B3'::text, 'B4'::text, 'CR'::text]))),
    CONSTRAINT valid_analysis_type CHECK ((analysis_type = ANY (ARRAY['Arch'::text, 'Architectural'::text, 'Architecture'::text, 'arch'::text])))
);


--
-- Name: COLUMN projects.country; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.country IS 'Country/jurisdiction for project (affects applicable standards and building codes)';


--
-- Name: COLUMN projects.analysis_type; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.analysis_type IS 'Analysis type: Piping (Corrosive) [GC-001+CC-001], Halo [Blue Halo], or Architecture [future]';


--
-- Name: COLUMN projects.project_code; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.project_code IS 'ISO 19650 Project Code string';


--
-- Name: COLUMN projects.originator; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.originator IS 'ISO 19650 Originator / Authoring organization code';


--
-- Name: COLUMN projects.volume_system; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.volume_system IS 'ISO 19650 Volume / Spatial system identifier';


--
-- Name: COLUMN projects.level; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.level IS 'ISO 19650 Level / Location breakdown';


--
-- Name: COLUMN projects.type; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.type IS 'ISO 19650 Type designation (e.g. M3, DR, RP)';


--
-- Name: COLUMN projects.role; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.role IS 'ISO 19650 Discipline role code (e.g. A, S, M)';


--
-- Name: COLUMN projects.number; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.number IS 'ISO 19650 Sequential document number';


--
-- Name: COLUMN projects.suitability_code; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.suitability_code IS 'ISO 19650 Suitability Code (S0-S4, A1-A4, B1-B4)';


--
-- Name: COLUMN projects.revision_code; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.revision_code IS 'ISO 19650 Revision Code (e.g. P01.01, C01)';


--
-- Name: COLUMN projects.cde_state; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.cde_state IS 'CDE Workflow State: WIP, SHARED, PUBLISHED, ARCHIVED';


--
-- Name: COLUMN projects.classification_standard; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.projects.classification_standard IS 'bSDD dictionary code (e.g. uniclass_2015, omniclass_2020, ifc_4.3) this project is classified against; NULL when no standard has been chosen yet';


--
-- Name: projects_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.projects ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.projects_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: report_artifacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.report_artifacts (
    id bigint NOT NULL,
    project_id bigint NOT NULL,
    artifact_type text NOT NULL,
    filename text NOT NULL,
    storage_ref text NOT NULL,
    content_type text DEFAULT 'application/octet-stream'::text NOT NULL,
    byte_size bigint NOT NULL,
    sha256 text NOT NULL,
    issue_count integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    ifc_file_id bigint,
    rule_folder text,
    ruleset_name text,
    created_by uuid,
    created_by_email text,
    CONSTRAINT report_artifacts_byte_size_check CHECK ((byte_size >= 0)),
    CONSTRAINT report_artifacts_issue_count_check CHECK ((issue_count >= 0)),
    CONSTRAINT report_artifacts_sha256_check CHECK ((length(sha256) = 64))
);


--
-- Name: report_artifacts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.report_artifacts ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.report_artifacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: role_permissions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.role_permissions (
    id bigint NOT NULL,
    organization_id bigint,
    action text NOT NULL,
    min_role text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT role_permissions_min_role_check CHECK ((min_role = ANY (ARRAY['owner'::text, 'admin'::text, 'member'::text])))
);


--
-- Name: role_permissions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.role_permissions ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.role_permissions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: rule_check_categories; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rule_check_categories (
    id bigint NOT NULL,
    name text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    target_ifc_classes text[] DEFAULT '{}'::text[] NOT NULL,
    sort_order integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE rule_check_categories; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.rule_check_categories IS 'Ordered check categories, per element type, used to group rule results in the analysis view.';


--
-- Name: rule_check_categories_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rule_check_categories ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rule_check_categories_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: rule_check_category_properties; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rule_check_category_properties (
    id bigint NOT NULL,
    target_ifc_class text NOT NULL,
    property_name text NOT NULL,
    check_category_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: rule_check_category_properties_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rule_check_category_properties ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rule_check_category_properties_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: rule_extraction_drafts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rule_extraction_drafts (
    id bigint NOT NULL,
    source_document_id bigint NOT NULL,
    source_node_id text,
    clause jsonb,
    proposed_rule jsonb NOT NULL,
    confidence double precision DEFAULT 0.8 NOT NULL,
    extraction_method text DEFAULT 'litellm_legacy'::text NOT NULL,
    status text DEFAULT 'pending_review'::text NOT NULL,
    reviewer_email text,
    reviewed_at timestamp with time zone,
    review_notes text,
    promoted_rule_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    source_snippet text,
    original_proposed_rule jsonb,
    bbox jsonb,
    source_element_id text,
    original_source_element_id text,
    CONSTRAINT rule_extraction_drafts_confidence_check CHECK (((confidence >= (0)::double precision) AND (confidence <= (1)::double precision))),
    CONSTRAINT rule_extraction_drafts_extraction_method_check CHECK ((extraction_method = ANY (ARRAY['llamaindex_pydantic'::text, 'litellm_legacy'::text]))),
    CONSTRAINT rule_extraction_drafts_status_check CHECK ((status = ANY (ARRAY['pending_review'::text, 'accepted'::text, 'rejected'::text, 'edited'::text])))
);


--
-- Name: TABLE rule_extraction_drafts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.rule_extraction_drafts IS 'LLM-extracted rule candidates awaiting review/promotion into public.rules; fixes the prior lack of a persisted extraction-draft state';


--
-- Name: COLUMN rule_extraction_drafts.source_document_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_extraction_drafts.source_document_id IS 'Foreign key to public.documents.id';


--
-- Name: COLUMN rule_extraction_drafts.source_node_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_extraction_drafts.source_node_id IS 'Links back to a DocumentNodeContract.node_id, when ingested via LlamaIndexIngestor';


--
-- Name: COLUMN rule_extraction_drafts.clause; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_extraction_drafts.clause IS 'JSON ClauseMetadata for the source clause, when known';


--
-- Name: COLUMN rule_extraction_drafts.proposed_rule; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_extraction_drafts.proposed_rule IS 'JSON RuleCreateRequest payload proposed by the extractor';


--
-- Name: COLUMN rule_extraction_drafts.promoted_rule_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_extraction_drafts.promoted_rule_id IS 'Set once the draft has been promoted into public.rules';


--
-- Name: COLUMN rule_extraction_drafts.source_snippet; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_extraction_drafts.source_snippet IS 'The originating DocumentNodeContract.text, carried forward so promote_draft() can populate rules.source_text';


--
-- Name: COLUMN rule_extraction_drafts.original_proposed_rule; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_extraction_drafts.original_proposed_rule IS 'The LLM-proposed rule as first extracted, captured only when a reviewer edits proposed_rule (status=edited). Null for drafts never edited.';


--
-- Name: COLUMN rule_extraction_drafts.bbox; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_extraction_drafts.bbox IS 'Source clause bounding box coordinates on the page for visual highlighting in PDF viewer: {l, t, r, b, coord_origin}';


--
-- Name: rule_extraction_drafts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rule_extraction_drafts ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rule_extraction_drafts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: rule_folders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rule_folders (
    id bigint NOT NULL,
    ruleset_id text DEFAULT ''::text NOT NULL,
    display_name text DEFAULT ''::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    mechanism_scope text DEFAULT ''::text NOT NULL,
    created_at text DEFAULT ''::text NOT NULL,
    updated_at text DEFAULT ''::text NOT NULL,
    category text DEFAULT 'Arch'::text NOT NULL,
    CONSTRAINT valid_rule_folder_category CHECK ((category = 'Arch'::text))
);


--
-- Name: COLUMN rule_folders.category; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_folders.category IS 'Ruleset category: Arch (architectural building code), Piping (MEP corrosion), or seismic (Blue Halo)';


--
-- Name: rule_folders_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rule_folders ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rule_folders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: rule_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rule_snapshots (
    id bigint NOT NULL,
    name text NOT NULL,
    source_ruleset_id text DEFAULT ''::text NOT NULL,
    source_mode text DEFAULT 'manual'::text NOT NULL,
    category text DEFAULT 'Arch'::text NOT NULL,
    rules_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    rule_count integer DEFAULT 0 NOT NULL,
    notes text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text DEFAULT ''::text NOT NULL,
    CONSTRAINT rule_snapshots_category_check CHECK ((category = ANY (ARRAY['Arch'::text, 'Piping'::text, 'seismic'::text]))),
    CONSTRAINT rule_snapshots_source_mode_check CHECK ((source_mode = ANY (ARRAY['pdf'::text, 'ids'::text, 'manual'::text, 'mixed'::text])))
);


--
-- Name: TABLE rule_snapshots; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.rule_snapshots IS 'Named, timestamped, frozen copies of a rule folder''s rules at save time — independent of subsequent edits to public.rules, and the source for the "configuration only" PDF export.';


--
-- Name: COLUMN rule_snapshots.source_ruleset_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_snapshots.source_ruleset_id IS 'ruleset_id the snapshot was taken from (informational; the live folder may since have changed or been deleted)';


--
-- Name: COLUMN rule_snapshots.source_mode; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_snapshots.source_mode IS 'How the snapshotted rules originated: pdf (LLM/regex extraction), ids (IDS import), manual, or mixed';


--
-- Name: COLUMN rule_snapshots.rules_json; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_snapshots.rules_json IS 'Frozen JSON array of rule rows (same shape as list_by_ruleset()) captured at snapshot time';


--
-- Name: COLUMN rule_snapshots.rule_count; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rule_snapshots.rule_count IS 'Denormalized count of rules_json entries, for fast list rendering without parsing JSONB';


--
-- Name: rule_snapshots_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rule_snapshots ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rule_snapshots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: rules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.rules (
    id bigint NOT NULL,
    reference text DEFAULT ''::text NOT NULL,
    rule_type text DEFAULT ''::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    target_ifc_class text DEFAULT ''::text NOT NULL,
    parameters text DEFAULT '{}'::text NOT NULL,
    created_at text DEFAULT ''::text NOT NULL,
    updated_at text DEFAULT ''::text NOT NULL,
    source_text text DEFAULT ''::text NOT NULL,
    property_set text DEFAULT ''::text NOT NULL,
    property_name text DEFAULT ''::text NOT NULL,
    fallback_property text DEFAULT ''::text NOT NULL,
    operator text DEFAULT ''::text NOT NULL,
    check_value text DEFAULT 'null'::text NOT NULL,
    value_min text DEFAULT 'null'::text NOT NULL,
    value_max text DEFAULT 'null'::text NOT NULL,
    unit text DEFAULT ''::text NOT NULL,
    applies_when text DEFAULT '{}'::text NOT NULL,
    severity text DEFAULT 'mandatory'::text NOT NULL,
    keyword text DEFAULT ''::text NOT NULL,
    compliance_type text DEFAULT ''::text NOT NULL,
    exceptions text DEFAULT '[]'::text NOT NULL,
    related_refs text DEFAULT '[]'::text NOT NULL,
    overridden_by text DEFAULT ''::text NOT NULL,
    confidence text DEFAULT ''::text NOT NULL,
    extraction_method text DEFAULT 'manual'::text NOT NULL,
    needs_review integer DEFAULT 0 NOT NULL,
    mechanism text DEFAULT ''::text NOT NULL,
    ruleset_id text DEFAULT ''::text NOT NULL,
    rule_category text DEFAULT 'property_check'::text NOT NULL,
    value_min_property text DEFAULT ''::text NOT NULL,
    value_max_property text DEFAULT ''::text NOT NULL,
    value_min_offset text DEFAULT '0'::text NOT NULL,
    value_max_offset text DEFAULT '0'::text NOT NULL,
    compare_property text DEFAULT ''::text NOT NULL,
    name_pattern text DEFAULT ''::text NOT NULL,
    uniqueness_scope text DEFAULT ''::text NOT NULL,
    category text DEFAULT 'Arch'::text NOT NULL,
    source_document_id bigint,
    rase_requirement text,
    rase_applicability jsonb,
    rase_selection jsonb,
    rase_exception jsonb,
    source_node_id text,
    source_page_number integer,
    source_bbox jsonb,
    source_element_id text,
    value_min_scale text DEFAULT '1'::text NOT NULL,
    value_max_scale text DEFAULT '1'::text NOT NULL,
    check_category_id bigint,
    CONSTRAINT valid_rule_category_domain CHECK (((category IS NULL) OR (category = 'Arch'::text)))
);


--
-- Name: COLUMN rules.category; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rules.category IS 'Domain category: Arch (architectural building code), Piping (MEP corrosion), or seismic (Blue Halo)';


--
-- Name: COLUMN rules.source_document_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rules.source_document_id IS 'FK to public.documents.id — the document this rule was extracted from, when known (NULL for manually-authored rules)';


--
-- Name: COLUMN rules.value_min_scale; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rules.value_min_scale IS 'Multiplier applied to value_min_property before value_min_offset is added: resolved_value_min = (property x scale) + offset. Default 1 (no-op).';


--
-- Name: COLUMN rules.value_max_scale; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rules.value_max_scale IS 'Multiplier applied to value_max_property before value_max_offset is added: resolved_value_max = (property x scale) + offset. Default 1 (no-op).';


--
-- Name: COLUMN rules.check_category_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.rules.check_category_id IS 'rule_check_categories entry this rule is grouped under in analysis results; NULL = uncategorized.';


--
-- Name: rules_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.rules ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.rules_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: scim_tokens; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.scim_tokens (
    id bigint NOT NULL,
    organization_id bigint NOT NULL,
    token_hash text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_used_at timestamp with time zone,
    revoked_at timestamp with time zone
);


--
-- Name: scim_tokens_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.scim_tokens ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.scim_tokens_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: unstructured_instances_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.parsing_engine_instances ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.unstructured_instances_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: uploaded_files; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.uploaded_files (
    id bigint NOT NULL,
    project_id bigint,
    kind text DEFAULT 'ifc'::text NOT NULL,
    filename text NOT NULL,
    storage_ref text NOT NULL,
    file_hash_sha256 text NOT NULL,
    size_bytes bigint DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT uploaded_files_kind_check CHECK ((kind = ANY (ARRAY['ifc'::text, 'document'::text, 'standard'::text])))
);


--
-- Name: TABLE uploaded_files; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.uploaded_files IS 'Storage references and SHA-256 digests for uploaded IFC models, documents and standards';


--
-- Name: COLUMN uploaded_files.project_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.uploaded_files.project_id IS 'Foreign key to public.projects.id (BIGINT); NULL until the project is created';


--
-- Name: COLUMN uploaded_files.storage_ref; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.uploaded_files.storage_ref IS 'ObjectStorage reference, e.g. sb://bucket/uploads/ifc/<uuid>_model.ifc';


--
-- Name: COLUMN uploaded_files.file_hash_sha256; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.uploaded_files.file_hash_sha256 IS 'Hex SHA-256 of the stored bytes; the cache key shared with the Phase 6B parser';


--
-- Name: uploaded_files_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.uploaded_files ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.uploaded_files_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: analysis_runs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.analysis_runs ALTER COLUMN id SET DEFAULT nextval('public.analysis_runs_id_seq'::regclass);


--
-- Name: analysis_runs analysis_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.analysis_runs
    ADD CONSTRAINT analysis_runs_pkey PRIMARY KEY (id);


--
-- Name: analysis_runs analysis_runs_run_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.analysis_runs
    ADD CONSTRAINT analysis_runs_run_key_key UNIQUE (run_key);


--
-- Name: app_settings app_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_settings
    ADD CONSTRAINT app_settings_pkey PRIMARY KEY (key);


--
-- Name: audit_log audit_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_log
    ADD CONSTRAINT audit_log_pkey PRIMARY KEY (id);


--
-- Name: bcf_comments bcf_comments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bcf_comments
    ADD CONSTRAINT bcf_comments_pkey PRIMARY KEY (guid);


--
-- Name: bcf_topics bcf_topics_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bcf_topics
    ADD CONSTRAINT bcf_topics_pkey PRIMARY KEY (guid);


--
-- Name: bcf_viewpoints bcf_viewpoints_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bcf_viewpoints
    ADD CONSTRAINT bcf_viewpoints_pkey PRIMARY KEY (guid);


--
-- Name: chat_conversations chat_conversations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_conversations
    ADD CONSTRAINT chat_conversations_pkey PRIMARY KEY (id);


--
-- Name: chat_messages chat_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_pkey PRIMARY KEY (id);


--
-- Name: document_pages document_pages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_pages
    ADD CONSTRAINT document_pages_pkey PRIMARY KEY (id);


--
-- Name: documents documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_pkey PRIMARY KEY (id);


--
-- Name: evaluation_findings evaluation_findings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evaluation_findings
    ADD CONSTRAINT evaluation_findings_pkey PRIMARY KEY (id);


--
-- Name: github_repositories github_repositories_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.github_repositories
    ADD CONSTRAINT github_repositories_pkey PRIMARY KEY (id);


--
-- Name: github_repositories github_repositories_url_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.github_repositories
    ADD CONSTRAINT github_repositories_url_key UNIQUE (url);


--
-- Name: group_project_grants group_project_grants_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.group_project_grants
    ADD CONSTRAINT group_project_grants_key UNIQUE (group_id, project_id);


--
-- Name: group_project_grants group_project_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.group_project_grants
    ADD CONSTRAINT group_project_grants_pkey PRIMARY KEY (id);


--
-- Name: groups groups_org_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.groups
    ADD CONSTRAINT groups_org_name_key UNIQUE (organization_id, name);


--
-- Name: groups groups_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.groups
    ADD CONSTRAINT groups_pkey PRIMARY KEY (id);


--
-- Name: llm_calls llm_calls_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_calls
    ADD CONSTRAINT llm_calls_pkey PRIMARY KEY (id);


--
-- Name: llm_provider_instances llm_provider_instances_org_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_provider_instances
    ADD CONSTRAINT llm_provider_instances_org_name_key UNIQUE (organization_id, name);


--
-- Name: llm_provider_instances llm_provider_instances_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_provider_instances
    ADD CONSTRAINT llm_provider_instances_pkey PRIMARY KEY (id);


--
-- Name: llm_task_model_assignments llm_task_model_assignments_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_task_model_assignments
    ADD CONSTRAINT llm_task_model_assignments_key UNIQUE (organization_id, task_key, provider_instance_id, model_id);


--
-- Name: llm_task_model_assignments llm_task_model_assignments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_task_model_assignments
    ADD CONSTRAINT llm_task_model_assignments_pkey PRIMARY KEY (id);


--
-- Name: memberships memberships_org_user_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memberships
    ADD CONSTRAINT memberships_org_user_key UNIQUE (organization_id, user_id);


--
-- Name: memberships memberships_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memberships
    ADD CONSTRAINT memberships_pkey PRIMARY KEY (id);


--
-- Name: model_enhancement_lineage model_enhancement_lineage_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_enhancement_lineage
    ADD CONSTRAINT model_enhancement_lineage_pkey PRIMARY KEY (id);


--
-- Name: model_enhancement_lineage model_enhancement_lineage_project_version_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_enhancement_lineage
    ADD CONSTRAINT model_enhancement_lineage_project_version_key UNIQUE (project_id, version);


--
-- Name: model_enhancement_version_counters model_enhancement_version_counters_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_enhancement_version_counters
    ADD CONSTRAINT model_enhancement_version_counters_pkey PRIMARY KEY (project_id);


--
-- Name: organization_document_grants organization_document_grants_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_document_grants
    ADD CONSTRAINT organization_document_grants_key UNIQUE (organization_id, document_id);


--
-- Name: organization_document_grants organization_document_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_document_grants
    ADD CONSTRAINT organization_document_grants_pkey PRIMARY KEY (id);


--
-- Name: organization_invites organization_invites_org_email_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_invites
    ADD CONSTRAINT organization_invites_org_email_key UNIQUE (organization_id, email);


--
-- Name: organization_invites organization_invites_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_invites
    ADD CONSTRAINT organization_invites_pkey PRIMARY KEY (id);


--
-- Name: organization_project_grants organization_project_grants_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_project_grants
    ADD CONSTRAINT organization_project_grants_key UNIQUE (organization_id, project_id);


--
-- Name: organization_project_grants organization_project_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_project_grants
    ADD CONSTRAINT organization_project_grants_pkey PRIMARY KEY (id);


--
-- Name: organization_ruleset_grants organization_ruleset_grants_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_ruleset_grants
    ADD CONSTRAINT organization_ruleset_grants_key UNIQUE (organization_id, ruleset_id);


--
-- Name: organization_ruleset_grants organization_ruleset_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_ruleset_grants
    ADD CONSTRAINT organization_ruleset_grants_pkey PRIMARY KEY (id);


--
-- Name: organizations organizations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organizations
    ADD CONSTRAINT organizations_pkey PRIMARY KEY (id);


--
-- Name: organizations organizations_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organizations
    ADD CONSTRAINT organizations_slug_key UNIQUE (slug);


--
-- Name: parsing_engine_instances parsing_engine_instances_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.parsing_engine_instances
    ADD CONSTRAINT parsing_engine_instances_pkey PRIMARY KEY (id);


--
-- Name: profiles profiles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profiles
    ADD CONSTRAINT profiles_pkey PRIMARY KEY (id);


--
-- Name: project_document_bindings project_document_bindings_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_document_bindings
    ADD CONSTRAINT project_document_bindings_key UNIQUE (project_id, document_id);


--
-- Name: project_document_bindings project_document_bindings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_document_bindings
    ADD CONSTRAINT project_document_bindings_pkey PRIMARY KEY (id);


--
-- Name: project_ifc_files project_ifc_files_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_ifc_files
    ADD CONSTRAINT project_ifc_files_pkey PRIMARY KEY (id);


--
-- Name: project_ruleset_bindings project_ruleset_bindings_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_ruleset_bindings
    ADD CONSTRAINT project_ruleset_bindings_key UNIQUE (project_id, ruleset_id);


--
-- Name: project_ruleset_bindings project_ruleset_bindings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_ruleset_bindings
    ADD CONSTRAINT project_ruleset_bindings_pkey PRIMARY KEY (id);


--
-- Name: projects projects_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.projects
    ADD CONSTRAINT projects_pkey PRIMARY KEY (id);


--
-- Name: report_artifacts report_artifacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_artifacts
    ADD CONSTRAINT report_artifacts_pkey PRIMARY KEY (id);


--
-- Name: report_artifacts report_artifacts_storage_ref_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_artifacts
    ADD CONSTRAINT report_artifacts_storage_ref_key UNIQUE (storage_ref);


--
-- Name: role_permissions role_permissions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.role_permissions
    ADD CONSTRAINT role_permissions_pkey PRIMARY KEY (id);


--
-- Name: role_permissions role_permissions_scope_action_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.role_permissions
    ADD CONSTRAINT role_permissions_scope_action_key UNIQUE NULLS NOT DISTINCT (organization_id, action);


--
-- Name: rule_check_categories rule_check_categories_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_check_categories
    ADD CONSTRAINT rule_check_categories_pkey PRIMARY KEY (id);


--
-- Name: rule_check_category_properties rule_check_category_properties_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_check_category_properties
    ADD CONSTRAINT rule_check_category_properties_pkey PRIMARY KEY (id);


--
-- Name: rule_extraction_drafts rule_extraction_drafts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_extraction_drafts
    ADD CONSTRAINT rule_extraction_drafts_pkey PRIMARY KEY (id);


--
-- Name: rule_folders rule_folders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_folders
    ADD CONSTRAINT rule_folders_pkey PRIMARY KEY (id);


--
-- Name: rule_snapshots rule_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_snapshots
    ADD CONSTRAINT rule_snapshots_pkey PRIMARY KEY (id);


--
-- Name: rules rules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rules
    ADD CONSTRAINT rules_pkey PRIMARY KEY (id);


--
-- Name: scim_tokens scim_tokens_org_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scim_tokens
    ADD CONSTRAINT scim_tokens_org_key UNIQUE (organization_id);


--
-- Name: scim_tokens scim_tokens_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scim_tokens
    ADD CONSTRAINT scim_tokens_pkey PRIMARY KEY (id);


--
-- Name: uploaded_files uploaded_files_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.uploaded_files
    ADD CONSTRAINT uploaded_files_pkey PRIMARY KEY (id);


--
-- Name: chat_conversations_document_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX chat_conversations_document_id_idx ON public.chat_conversations USING btree (document_id);


--
-- Name: evaluation_findings_ifc_file_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX evaluation_findings_ifc_file_id_idx ON public.evaluation_findings USING btree (ifc_file_id);


--
-- Name: github_repositories_organization_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX github_repositories_organization_id_idx ON public.github_repositories USING btree (organization_id);


--
-- Name: group_project_grants_project_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX group_project_grants_project_id_idx ON public.group_project_grants USING btree (project_id);


--
-- Name: groups_organization_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX groups_organization_id_idx ON public.groups USING btree (organization_id);


--
-- Name: idx_analysis_runs_project_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_analysis_runs_project_created ON public.analysis_runs USING btree (project_id, created_at DESC);


--
-- Name: idx_audit_log_actor; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_audit_log_actor ON public.audit_log USING btree (actor_id);


--
-- Name: idx_audit_log_occurred_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_audit_log_occurred_at ON public.audit_log USING btree (occurred_at DESC);


--
-- Name: idx_audit_log_organization; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_audit_log_organization ON public.audit_log USING btree (organization_id);


--
-- Name: idx_bcf_comments_topic; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bcf_comments_topic ON public.bcf_comments USING btree (topic_guid);


--
-- Name: idx_bcf_topics_project; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bcf_topics_project ON public.bcf_topics USING btree (project_id);


--
-- Name: idx_bcf_viewpoints_topic; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_bcf_viewpoints_topic ON public.bcf_viewpoints USING btree (topic_guid);


--
-- Name: idx_chat_conversations_pinned; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_conversations_pinned ON public.chat_conversations USING btree (project_id, is_pinned);


--
-- Name: idx_chat_conversations_project_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_conversations_project_updated ON public.chat_conversations USING btree (project_id, updated_at DESC);


--
-- Name: idx_chat_conversations_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_conversations_user ON public.chat_conversations USING btree (user_id);


--
-- Name: idx_chat_messages_conversation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_messages_conversation ON public.chat_messages USING btree (conversation_id, created_at);


--
-- Name: idx_document_pages_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_document_pages_document_id ON public.document_pages USING btree (document_id);


--
-- Name: idx_document_pages_unique_page; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_document_pages_unique_page ON public.document_pages USING btree (document_id, page_number);


--
-- Name: idx_documents_cde_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_cde_state ON public.documents USING btree (cde_state);


--
-- Name: idx_documents_doc_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_doc_type ON public.documents USING btree (doc_type);


--
-- Name: idx_documents_md5_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_md5_hash ON public.documents USING btree (md5_hash);


--
-- Name: idx_documents_suitability; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_suitability ON public.documents USING btree (suitability_code);


--
-- Name: idx_evaluation_findings_human_verdict; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_evaluation_findings_human_verdict ON public.evaluation_findings USING btree (human_verdict);


--
-- Name: idx_evaluation_findings_project_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_evaluation_findings_project_id ON public.evaluation_findings USING btree (project_id);


--
-- Name: idx_evaluation_findings_rule_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_evaluation_findings_rule_id ON public.evaluation_findings USING btree (rule_id);


--
-- Name: idx_github_repositories_owner_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_github_repositories_owner_name ON public.github_repositories USING btree (owner, name);


--
-- Name: idx_github_repositories_url; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_github_repositories_url ON public.github_repositories USING btree (url);


--
-- Name: idx_llm_calls_context; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_calls_context ON public.llm_calls USING btree (context);


--
-- Name: idx_llm_calls_occurred_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_calls_occurred_at ON public.llm_calls USING btree (occurred_at DESC);


--
-- Name: idx_llm_calls_organization; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_calls_organization ON public.llm_calls USING btree (organization_id);


--
-- Name: idx_llm_calls_project; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_calls_project ON public.llm_calls USING btree (project_id);


--
-- Name: idx_llm_provider_instances_org; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_provider_instances_org ON public.llm_provider_instances USING btree (organization_id);


--
-- Name: idx_llm_task_model_assignments_org_task; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_llm_task_model_assignments_org_task ON public.llm_task_model_assignments USING btree (organization_id, task_key);


--
-- Name: idx_model_enhancement_lineage_ifc_file_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_model_enhancement_lineage_ifc_file_id ON public.model_enhancement_lineage USING btree (ifc_file_id);


--
-- Name: idx_parsing_engine_instances_enabled; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_parsing_engine_instances_enabled ON public.parsing_engine_instances USING btree (is_enabled);


--
-- Name: idx_parsing_engine_instances_org; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_parsing_engine_instances_org ON public.parsing_engine_instances USING btree (organization_id);


--
-- Name: idx_project_ifc_files_cde_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_project_ifc_files_cde_state ON public.project_ifc_files USING btree (cde_state);


--
-- Name: idx_project_ifc_files_project_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_project_ifc_files_project_id ON public.project_ifc_files USING btree (project_id);


--
-- Name: idx_project_ifc_files_project_primary; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_project_ifc_files_project_primary ON public.project_ifc_files USING btree (project_id, is_primary);


--
-- Name: idx_projects_analysis_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_projects_analysis_type ON public.projects USING btree (analysis_type);


--
-- Name: idx_projects_cde_state; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_projects_cde_state ON public.projects USING btree (cde_state);


--
-- Name: idx_projects_country; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_projects_country ON public.projects USING btree (country);


--
-- Name: idx_projects_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_projects_status ON public.projects USING btree (status);


--
-- Name: idx_projects_suitability_revision; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_projects_suitability_revision ON public.projects USING btree (suitability_code, revision_code);


--
-- Name: idx_report_artifacts_ifc_file_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_report_artifacts_ifc_file_id ON public.report_artifacts USING btree (ifc_file_id);


--
-- Name: idx_report_artifacts_rule_folder; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_report_artifacts_rule_folder ON public.report_artifacts USING btree (rule_folder);


--
-- Name: idx_role_permissions_org; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_role_permissions_org ON public.role_permissions USING btree (organization_id);


--
-- Name: idx_rule_extraction_drafts_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rule_extraction_drafts_document_id ON public.rule_extraction_drafts USING btree (source_document_id);


--
-- Name: idx_rule_extraction_drafts_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rule_extraction_drafts_status ON public.rule_extraction_drafts USING btree (status);


--
-- Name: idx_rule_folders_category; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rule_folders_category ON public.rule_folders USING btree (category);


--
-- Name: idx_rule_snapshots_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rule_snapshots_created_at ON public.rule_snapshots USING btree (created_at DESC);


--
-- Name: idx_rule_snapshots_source_ruleset_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rule_snapshots_source_ruleset_id ON public.rule_snapshots USING btree (source_ruleset_id);


--
-- Name: idx_rules_category; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rules_category ON public.rules USING btree (category);


--
-- Name: idx_rules_check_category_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rules_check_category_id ON public.rules USING btree (check_category_id);


--
-- Name: idx_rules_mechanism; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rules_mechanism ON public.rules USING btree (mechanism);


--
-- Name: idx_rules_needs_review; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rules_needs_review ON public.rules USING btree (needs_review);


--
-- Name: idx_rules_ruleset_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rules_ruleset_id ON public.rules USING btree (ruleset_id);


--
-- Name: idx_rules_severity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rules_severity ON public.rules USING btree (severity);


--
-- Name: idx_rules_source_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rules_source_document_id ON public.rules USING btree (source_document_id);


--
-- Name: idx_rules_target_ifc_class; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_rules_target_ifc_class ON public.rules USING btree (target_ifc_class);


--
-- Name: idx_scim_tokens_org; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_scim_tokens_org ON public.scim_tokens USING btree (organization_id);


--
-- Name: idx_uploaded_files_hash; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uploaded_files_hash ON public.uploaded_files USING btree (file_hash_sha256);


--
-- Name: idx_uploaded_files_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uploaded_files_kind ON public.uploaded_files USING btree (kind);


--
-- Name: idx_uploaded_files_project_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_uploaded_files_project_id ON public.uploaded_files USING btree (project_id);


--
-- Name: llm_provider_instances_single_default_per_org; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX llm_provider_instances_single_default_per_org ON public.llm_provider_instances USING btree (organization_id) WHERE is_default;


--
-- Name: llm_task_model_assignments_provider_instance_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX llm_task_model_assignments_provider_instance_id_idx ON public.llm_task_model_assignments USING btree (provider_instance_id);


--
-- Name: llm_task_model_assignments_single_default_per_task; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX llm_task_model_assignments_single_default_per_task ON public.llm_task_model_assignments USING btree (organization_id, task_key) WHERE is_default;


--
-- Name: memberships_group_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX memberships_group_id_idx ON public.memberships USING btree (group_id);


--
-- Name: memberships_organization_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX memberships_organization_id_idx ON public.memberships USING btree (organization_id);


--
-- Name: memberships_user_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX memberships_user_id_idx ON public.memberships USING btree (user_id);


--
-- Name: model_enhancement_lineage_project_source_sha256_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX model_enhancement_lineage_project_source_sha256_key ON public.model_enhancement_lineage USING btree (project_id, source_sha256) WHERE (source_sha256 IS NOT NULL);


--
-- Name: organization_document_grants_document_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX organization_document_grants_document_id_idx ON public.organization_document_grants USING btree (document_id);


--
-- Name: organization_invites_email_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX organization_invites_email_idx ON public.organization_invites USING btree (lower(email));


--
-- Name: organization_invites_email_plain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX organization_invites_email_plain_idx ON public.organization_invites USING btree (email);


--
-- Name: organization_invites_organization_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX organization_invites_organization_id_idx ON public.organization_invites USING btree (organization_id);


--
-- Name: organization_project_grants_project_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX organization_project_grants_project_id_idx ON public.organization_project_grants USING btree (project_id);


--
-- Name: organization_ruleset_grants_ruleset_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX organization_ruleset_grants_ruleset_id_idx ON public.organization_ruleset_grants USING btree (ruleset_id);


--
-- Name: parsing_engine_instances_org_name_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX parsing_engine_instances_org_name_key ON public.parsing_engine_instances USING btree (organization_id, name) WHERE (organization_id IS NOT NULL);


--
-- Name: parsing_engine_instances_platform_name_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX parsing_engine_instances_platform_name_key ON public.parsing_engine_instances USING btree (name) WHERE (organization_id IS NULL);


--
-- Name: parsing_engine_instances_single_default_per_org; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX parsing_engine_instances_single_default_per_org ON public.parsing_engine_instances USING btree (organization_id) WHERE (is_default AND (organization_id IS NOT NULL));


--
-- Name: parsing_engine_instances_single_default_platform; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX parsing_engine_instances_single_default_platform ON public.parsing_engine_instances USING btree (is_default) WHERE (is_default AND (organization_id IS NULL));


--
-- Name: profiles_default_organization_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX profiles_default_organization_id_idx ON public.profiles USING btree (default_organization_id);


--
-- Name: profiles_email_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX profiles_email_idx ON public.profiles USING btree (lower(email));


--
-- Name: project_document_bindings_document_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX project_document_bindings_document_id_idx ON public.project_document_bindings USING btree (document_id);


--
-- Name: project_ruleset_bindings_ruleset_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX project_ruleset_bindings_ruleset_id_idx ON public.project_ruleset_bindings USING btree (ruleset_id);


--
-- Name: projects_organization_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX projects_organization_id_idx ON public.projects USING btree (organization_id);


--
-- Name: report_artifacts_created_by_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX report_artifacts_created_by_idx ON public.report_artifacts USING btree (created_by);


--
-- Name: report_artifacts_project_type_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX report_artifacts_project_type_created_idx ON public.report_artifacts USING btree (project_id, artifact_type, created_at DESC);


--
-- Name: rule_check_category_properties_check_category_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX rule_check_category_properties_check_category_id_idx ON public.rule_check_category_properties USING btree (check_category_id);


--
-- Name: rule_extraction_drafts_promoted_rule_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX rule_extraction_drafts_promoted_rule_id_idx ON public.rule_extraction_drafts USING btree (promoted_rule_id);


--
-- Name: rule_folders_ruleset_id_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX rule_folders_ruleset_id_key ON public.rule_folders USING btree (lower(ruleset_id)) WHERE (ruleset_id <> ''::text);


--
-- Name: uq_project_ifc_files_one_primary; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_project_ifc_files_one_primary ON public.project_ifc_files USING btree (project_id) WHERE is_primary;


--
-- Name: uq_rule_check_categories_name_classes; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_rule_check_categories_name_classes ON public.rule_check_categories USING btree (name, target_ifc_classes);


--
-- Name: uq_rule_check_category_properties_class_prop; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_rule_check_category_properties_class_prop ON public.rule_check_category_properties USING btree (lower(target_ifc_class), lower(property_name));


--
-- Name: documents trg_documents_cde_guard; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_documents_cde_guard BEFORE UPDATE ON public.documents FOR EACH ROW EXECUTE FUNCTION public.prevent_published_cde_mutation_generic();


--
-- Name: project_ifc_files trg_project_ifc_files_cde_guard; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_project_ifc_files_cde_guard BEFORE UPDATE ON public.project_ifc_files FOR EACH ROW EXECUTE FUNCTION public.prevent_published_cde_mutation_generic();


--
-- Name: projects trg_projects_cde_guard; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_projects_cde_guard BEFORE UPDATE ON public.projects FOR EACH ROW EXECUTE FUNCTION public.prevent_published_cde_mutation();


--
-- Name: analysis_runs analysis_runs_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.analysis_runs
    ADD CONSTRAINT analysis_runs_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: audit_log audit_log_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_log
    ADD CONSTRAINT audit_log_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE SET NULL;


--
-- Name: bcf_comments bcf_comments_topic_guid_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bcf_comments
    ADD CONSTRAINT bcf_comments_topic_guid_fkey FOREIGN KEY (topic_guid) REFERENCES public.bcf_topics(guid) ON DELETE CASCADE;


--
-- Name: bcf_viewpoints bcf_viewpoints_topic_guid_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.bcf_viewpoints
    ADD CONSTRAINT bcf_viewpoints_topic_guid_fkey FOREIGN KEY (topic_guid) REFERENCES public.bcf_topics(guid) ON DELETE CASCADE;


--
-- Name: chat_conversations chat_conversations_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_conversations
    ADD CONSTRAINT chat_conversations_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE SET NULL;


--
-- Name: chat_conversations chat_conversations_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_conversations
    ADD CONSTRAINT chat_conversations_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: chat_conversations chat_conversations_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_conversations
    ADD CONSTRAINT chat_conversations_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE SET NULL;


--
-- Name: chat_messages chat_messages_conversation_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_conversation_id_fkey FOREIGN KEY (conversation_id) REFERENCES public.chat_conversations(id) ON DELETE CASCADE;


--
-- Name: document_pages document_pages_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_pages
    ADD CONSTRAINT document_pages_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;


--
-- Name: evaluation_findings evaluation_findings_ifc_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evaluation_findings
    ADD CONSTRAINT evaluation_findings_ifc_file_id_fkey FOREIGN KEY (ifc_file_id) REFERENCES public.project_ifc_files(id) ON DELETE SET NULL;


--
-- Name: evaluation_findings evaluation_findings_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evaluation_findings
    ADD CONSTRAINT evaluation_findings_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: evaluation_findings evaluation_findings_rule_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evaluation_findings
    ADD CONSTRAINT evaluation_findings_rule_id_fkey FOREIGN KEY (rule_id) REFERENCES public.rules(id) ON DELETE SET NULL;


--
-- Name: github_repositories github_repositories_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.github_repositories
    ADD CONSTRAINT github_repositories_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: group_project_grants group_project_grants_group_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.group_project_grants
    ADD CONSTRAINT group_project_grants_group_id_fkey FOREIGN KEY (group_id) REFERENCES public.groups(id) ON DELETE CASCADE;


--
-- Name: group_project_grants group_project_grants_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.group_project_grants
    ADD CONSTRAINT group_project_grants_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: groups groups_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.groups
    ADD CONSTRAINT groups_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: llm_calls llm_calls_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_calls
    ADD CONSTRAINT llm_calls_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE SET NULL;


--
-- Name: llm_calls llm_calls_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_calls
    ADD CONSTRAINT llm_calls_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE SET NULL;


--
-- Name: llm_provider_instances llm_provider_instances_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_provider_instances
    ADD CONSTRAINT llm_provider_instances_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: llm_task_model_assignments llm_task_model_assignments_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_task_model_assignments
    ADD CONSTRAINT llm_task_model_assignments_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: llm_task_model_assignments llm_task_model_assignments_provider_instance_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.llm_task_model_assignments
    ADD CONSTRAINT llm_task_model_assignments_provider_instance_id_fkey FOREIGN KEY (provider_instance_id) REFERENCES public.llm_provider_instances(id) ON DELETE CASCADE;


--
-- Name: memberships memberships_group_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memberships
    ADD CONSTRAINT memberships_group_id_fkey FOREIGN KEY (group_id) REFERENCES public.groups(id) ON DELETE SET NULL;


--
-- Name: memberships memberships_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memberships
    ADD CONSTRAINT memberships_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: memberships memberships_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.memberships
    ADD CONSTRAINT memberships_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: model_enhancement_lineage model_enhancement_lineage_ifc_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_enhancement_lineage
    ADD CONSTRAINT model_enhancement_lineage_ifc_file_id_fkey FOREIGN KEY (ifc_file_id) REFERENCES public.project_ifc_files(id) ON DELETE SET NULL;


--
-- Name: model_enhancement_lineage model_enhancement_lineage_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_enhancement_lineage
    ADD CONSTRAINT model_enhancement_lineage_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: model_enhancement_version_counters model_enhancement_version_counters_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_enhancement_version_counters
    ADD CONSTRAINT model_enhancement_version_counters_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: organization_document_grants organization_document_grants_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_document_grants
    ADD CONSTRAINT organization_document_grants_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;


--
-- Name: organization_document_grants organization_document_grants_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_document_grants
    ADD CONSTRAINT organization_document_grants_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: organization_invites organization_invites_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_invites
    ADD CONSTRAINT organization_invites_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: organization_project_grants organization_project_grants_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_project_grants
    ADD CONSTRAINT organization_project_grants_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: organization_project_grants organization_project_grants_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_project_grants
    ADD CONSTRAINT organization_project_grants_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: organization_ruleset_grants organization_ruleset_grants_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organization_ruleset_grants
    ADD CONSTRAINT organization_ruleset_grants_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: parsing_engine_instances parsing_engine_instances_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.parsing_engine_instances
    ADD CONSTRAINT parsing_engine_instances_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: profiles profiles_default_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profiles
    ADD CONSTRAINT profiles_default_organization_id_fkey FOREIGN KEY (default_organization_id) REFERENCES public.organizations(id);


--
-- Name: profiles profiles_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profiles
    ADD CONSTRAINT profiles_id_fkey FOREIGN KEY (id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: project_document_bindings project_document_bindings_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_document_bindings
    ADD CONSTRAINT project_document_bindings_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;


--
-- Name: project_document_bindings project_document_bindings_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_document_bindings
    ADD CONSTRAINT project_document_bindings_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: project_ifc_files project_ifc_files_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_ifc_files
    ADD CONSTRAINT project_ifc_files_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: project_ruleset_bindings project_ruleset_bindings_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_ruleset_bindings
    ADD CONSTRAINT project_ruleset_bindings_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: projects projects_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.projects
    ADD CONSTRAINT projects_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: report_artifacts report_artifacts_created_by_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_artifacts
    ADD CONSTRAINT report_artifacts_created_by_fkey FOREIGN KEY (created_by) REFERENCES auth.users(id) ON DELETE SET NULL;


--
-- Name: report_artifacts report_artifacts_ifc_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_artifacts
    ADD CONSTRAINT report_artifacts_ifc_file_id_fkey FOREIGN KEY (ifc_file_id) REFERENCES public.project_ifc_files(id) ON DELETE SET NULL;


--
-- Name: report_artifacts report_artifacts_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_artifacts
    ADD CONSTRAINT report_artifacts_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: role_permissions role_permissions_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.role_permissions
    ADD CONSTRAINT role_permissions_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: rule_check_category_properties rule_check_category_properties_check_category_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_check_category_properties
    ADD CONSTRAINT rule_check_category_properties_check_category_id_fkey FOREIGN KEY (check_category_id) REFERENCES public.rule_check_categories(id) ON DELETE CASCADE;


--
-- Name: rule_extraction_drafts rule_extraction_drafts_promoted_rule_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_extraction_drafts
    ADD CONSTRAINT rule_extraction_drafts_promoted_rule_id_fkey FOREIGN KEY (promoted_rule_id) REFERENCES public.rules(id) ON DELETE SET NULL;


--
-- Name: rule_extraction_drafts rule_extraction_drafts_source_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rule_extraction_drafts
    ADD CONSTRAINT rule_extraction_drafts_source_document_id_fkey FOREIGN KEY (source_document_id) REFERENCES public.documents(id) ON DELETE CASCADE;


--
-- Name: rules rules_check_category_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rules
    ADD CONSTRAINT rules_check_category_id_fkey FOREIGN KEY (check_category_id) REFERENCES public.rule_check_categories(id) ON DELETE SET NULL;


--
-- Name: rules rules_source_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.rules
    ADD CONSTRAINT rules_source_document_id_fkey FOREIGN KEY (source_document_id) REFERENCES public.documents(id) ON DELETE SET NULL;


--
-- Name: scim_tokens scim_tokens_organization_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.scim_tokens
    ADD CONSTRAINT scim_tokens_organization_id_fkey FOREIGN KEY (organization_id) REFERENCES public.organizations(id) ON DELETE CASCADE;


--
-- Name: uploaded_files uploaded_files_project_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.uploaded_files
    ADD CONSTRAINT uploaded_files_project_id_fkey FOREIGN KEY (project_id) REFERENCES public.projects(id) ON DELETE CASCADE;


--
-- Name: analysis_runs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.analysis_runs ENABLE ROW LEVEL SECURITY;

--
-- Name: app_settings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.app_settings ENABLE ROW LEVEL SECURITY;

--
-- Name: audit_log; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.audit_log ENABLE ROW LEVEL SECURITY;

--
-- Name: bcf_comments; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.bcf_comments ENABLE ROW LEVEL SECURITY;

--
-- Name: bcf_topics; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.bcf_topics ENABLE ROW LEVEL SECURITY;

--
-- Name: bcf_viewpoints; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.bcf_viewpoints ENABLE ROW LEVEL SECURITY;

--
-- Name: chat_conversations; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.chat_conversations ENABLE ROW LEVEL SECURITY;

--
-- Name: chat_messages; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.chat_messages ENABLE ROW LEVEL SECURITY;

--
-- Name: document_pages; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.document_pages ENABLE ROW LEVEL SECURITY;

--
-- Name: documents; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.documents ENABLE ROW LEVEL SECURITY;

--
-- Name: evaluation_findings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.evaluation_findings ENABLE ROW LEVEL SECURITY;

--
-- Name: github_repositories; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.github_repositories ENABLE ROW LEVEL SECURITY;

--
-- Name: group_project_grants; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.group_project_grants ENABLE ROW LEVEL SECURITY;

--
-- Name: groups; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.groups ENABLE ROW LEVEL SECURITY;

--
-- Name: llm_calls; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.llm_calls ENABLE ROW LEVEL SECURITY;

--
-- Name: llm_provider_instances; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.llm_provider_instances ENABLE ROW LEVEL SECURITY;

--
-- Name: llm_task_model_assignments; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.llm_task_model_assignments ENABLE ROW LEVEL SECURITY;

--
-- Name: memberships; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.memberships ENABLE ROW LEVEL SECURITY;

--
-- Name: model_enhancement_lineage; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.model_enhancement_lineage ENABLE ROW LEVEL SECURITY;

--
-- Name: model_enhancement_version_counters; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.model_enhancement_version_counters ENABLE ROW LEVEL SECURITY;

--
-- Name: organization_document_grants; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.organization_document_grants ENABLE ROW LEVEL SECURITY;

--
-- Name: organization_invites; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.organization_invites ENABLE ROW LEVEL SECURITY;

--
-- Name: organization_project_grants; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.organization_project_grants ENABLE ROW LEVEL SECURITY;

--
-- Name: organization_ruleset_grants; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.organization_ruleset_grants ENABLE ROW LEVEL SECURITY;

--
-- Name: organizations; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.organizations ENABLE ROW LEVEL SECURITY;

--
-- Name: parsing_engine_instances; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.parsing_engine_instances ENABLE ROW LEVEL SECURITY;

--
-- Name: profiles; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;

--
-- Name: project_document_bindings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.project_document_bindings ENABLE ROW LEVEL SECURITY;

--
-- Name: project_ifc_files; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.project_ifc_files ENABLE ROW LEVEL SECURITY;

--
-- Name: project_ruleset_bindings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.project_ruleset_bindings ENABLE ROW LEVEL SECURITY;

--
-- Name: projects; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.projects ENABLE ROW LEVEL SECURITY;

--
-- Name: report_artifacts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.report_artifacts ENABLE ROW LEVEL SECURITY;

--
-- Name: role_permissions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.role_permissions ENABLE ROW LEVEL SECURITY;

--
-- Name: rule_check_categories; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.rule_check_categories ENABLE ROW LEVEL SECURITY;

--
-- Name: rule_check_category_properties; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.rule_check_category_properties ENABLE ROW LEVEL SECURITY;

--
-- Name: rule_extraction_drafts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.rule_extraction_drafts ENABLE ROW LEVEL SECURITY;

--
-- Name: rule_folders; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.rule_folders ENABLE ROW LEVEL SECURITY;

--
-- Name: rule_snapshots; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.rule_snapshots ENABLE ROW LEVEL SECURITY;

--
-- Name: rules; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.rules ENABLE ROW LEVEL SECURITY;

--
-- Name: scim_tokens; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.scim_tokens ENABLE ROW LEVEL SECURITY;

--
-- Name: uploaded_files; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.uploaded_files ENABLE ROW LEVEL SECURITY;

--
-- PostgreSQL database dump complete
--



-- New projects belong to this organization until someone chooses another.
INSERT INTO public.organizations (id, name, slug) VALUES (1, 'Default Organization', 'default') ON CONFLICT DO NOTHING;
SELECT pg_catalog.setval(pg_get_serial_sequence('public.organizations', 'id'), 1, true);

--
-- PostgreSQL database dump
--


-- Dumped from database version 17.6
-- Dumped by pg_dump version 17.6

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Data for Name: role_permissions; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.role_permissions (id, organization_id, action, min_role, updated_at) OVERRIDING SYSTEM VALUE VALUES (1, NULL, 'manage_org_members', 'admin', '2026-09-15 09:19:18.805152+00');
INSERT INTO public.role_permissions (id, organization_id, action, min_role, updated_at) OVERRIDING SYSTEM VALUE VALUES (2, NULL, 'manage_llm_providers', 'admin', '2026-09-15 09:19:18.805152+00');
INSERT INTO public.role_permissions (id, organization_id, action, min_role, updated_at) OVERRIDING SYSTEM VALUE VALUES (3, NULL, 'manage_project_bindings', 'admin', '2026-09-15 09:19:18.805152+00');
INSERT INTO public.role_permissions (id, organization_id, action, min_role, updated_at) OVERRIDING SYSTEM VALUE VALUES (4, NULL, 'manage_parsing_engines', 'admin', '2026-09-15 09:19:18.805152+00');
INSERT INTO public.role_permissions (id, organization_id, action, min_role, updated_at) OVERRIDING SYSTEM VALUE VALUES (5, NULL, 'manage_scim', 'admin', '2026-09-15 10:41:02.885128+00');
INSERT INTO public.role_permissions (id, organization_id, action, min_role, updated_at) OVERRIDING SYSTEM VALUE VALUES (6, NULL, 'approve_cde', 'admin', '2026-12-28 11:03:39.303465+00');


--
-- Data for Name: rule_check_categories; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (1, 'Core Dimensions and Relationships', 'Fundamental size, opening, host, storey, building, and space relationships used by many downstream tests.', '{IfcWindow}', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (2, 'Fire and Smoke Protection', 'Fire-rating, smoke-control, and exterior-context evidence used for protected-opening applicability and checks.', '{IfcWindow}', 2, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (3, 'Energy Performance', 'Thermal, solar, glazing-fraction, and air-leakage values used in envelope performance checks.', '{IfcWindow}', 3, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (4, 'Emergency Escape', 'Clear opening dimensions and sill position used for emergency escape and rescue-opening checks.', '{IfcWindow}', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (5, 'Acoustic and Materials', 'Acoustic performance and the main frame/glazing construction information.', '{IfcWindow}', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (6, 'Safety, Security and Glazing', 'Safety-glazing and security evidence used to verify hazardous-location and product requirements.', '{IfcWindow}', 6, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (7, 'Light, Ventilation and Space Ratios', 'Glazing, optical, openable-area, and floor-area ratios used for daylight and natural-ventilation testing.', '{IfcWindow}', 7, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (8, 'Type, Naming and Identification', 'Window identity, type assignment, naming, marks, family, and standardized type descriptors.', '{IfcWindow}', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (9, 'Classification and Manufacturer Data', 'Project classification references and manufacturer/product identification.', '{IfcWindow}', 9, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (10, 'Geometry and Placement Validation', 'Geometry estimates, placement checks, intersections, containment, and geometric health tests.', '{IfcWindow}', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (11, 'Consistency and Cross-Validation', 'Repeatable comparisons between authored values, geometry, occurrences, and assigned types.', '{IfcWindow}', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (12, 'Units, Global IDs and Provenance', 'Project units, persistent IFC identifiers, and reporting provenance needed for traceable results.', '{IfcWindow}', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (13, 'IFC Source, Units and Coordinate Context', 'File provenance, schema, export metadata, project units, geometric precision, and world-coordinate context.', '{IfcDoor}', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (14, 'Door Element and Type Identity', 'Persistent identifiers, IFC class, occurrence naming, assigned type, predefined type, tags, and lifecycle metadata.', '{IfcDoor}', 2, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (15, 'Spatial Location and Placement', 'Project, site, building, storey, insertion point, local axes, and global placement information.', '{IfcDoor}', 3, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (16, 'Opening, Host, Space and Relationship Context', 'Door-to-opening, opening-to-host, aggregation, connectivity, spatial boundaries, groups, and classification relationships.', '{IfcDoor}', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (17, 'Core Door Dimensions and Geometry', 'Overall width/height, base quantities, representation availability, profile/swing graphics, and basic geometry outputs.', '{IfcDoor}', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (18, 'Door Operation, Swing and Panel Configuration', 'Standard operation enums, user-defined operation, parameter precedence, opening direction, legacy style fields, and panel configuration.', '{IfcDoor}', 6, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (19, 'Door Lining, Threshold, Transom and Casing Properties', 'Standard IFC door-lining parameters describing frame depth/thickness, threshold, transom, casing, and panel offsets.', '{IfcDoor}', 7, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (20, 'Door Panel / Leaf Properties', 'Authored leaf depth, panel operation, panel width ratio, and panel position for single- and multi-leaf doors.', '{IfcDoor}', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (21, 'Door Common Performance and Life-Safety Properties', 'All standard Pset_DoorCommon fields, including fire, acoustic, security, durability, environmental, accessibility, exit, drive, closing, smoke, and thermal data.', '{IfcDoor}', 9, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (22, 'Door Glazing Properties', 'Standard door/window glazing properties for layer count, thicknesses, gas, tint, safety glass, optical/solar performance, and glazing U-values.', '{IfcDoor}', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (23, 'Materials, Product Data and Evidence', 'Material associations, surface styles, component material labels, manufacturer/model data, and documentary evidence references.', '{IfcDoor}', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (24, 'Classification, Documents, Assignments and Assembly Context', 'External classifications/documents, group/process/resource assignments, and assembly membership such as curtain-wall integration.', '{IfcDoor}', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (25, 'Geometry-Derived Clear Opening and Accessibility Measurements', 'Code-neutral measurements that BIMGuard can derive from IFC geometry but which are not consistently stored as standard door attributes.', '{IfcDoor}', 13, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (26, 'Geometry-Derived Swing, Clearance and Interaction Context', 'Swing envelopes, clashes, approach spacing, orientation, and geometric consistency between the door and its opening/host context.', '{IfcDoor}', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (27, 'IFC Source, Units and Coordinate Context', 'File provenance, schema, export metadata, project units, geometric precision, and world-coordinate context.', '{IfcStair,IfcStairFlight,IfcRailing}', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (28, 'Shared Element and Type Identity', 'Persistent identifiers, IFC class, occurrence naming, assigned type, predefined type, and lifecycle status.', '{IfcStair,IfcStairFlight,IfcRailing}', 2, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (29, 'Spatial Location and Placement', 'Project, site, building, storey, served-storey, insertion point, and local/global placement information.', '{IfcStair,IfcStairFlight,IfcRailing}', 3, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (30, 'Shared Geometry, Relationships and Associations', 'Representation availability, bounding geometry, decomposition, connectivity, spatial references, classification, and documents.', '{IfcStair,IfcStairFlight,IfcRailing}', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (31, 'Materials, Product Data and Evidence', 'Material and surface-style associations plus manufacturer, model, and performance-certificate evidence.', '{IfcStair,IfcStairFlight,IfcRailing}', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (32, 'Stair, Flight and Landing Identity', 'Stair configuration, flight configuration, landing classification, assembly representation, and component counts.', '{IfcStair,IfcStairFlight,IfcRailing}', 6, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (33, 'Whole-Stair Authored Properties', 'All properties in Pset_StairCommon, including dimensions, accessibility flags, exterior status, fire information, and load-bearing status.', '{IfcStair,IfcStairFlight,IfcRailing}', 7, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (34, 'Stair-Flight Authored Properties', 'All properties in Pset_StairFlightCommon, with IFC2x3 legacy-attribute fallback where applicable.', '{IfcStair,IfcStairFlight,IfcRailing}', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (35, 'Flight and Landing IFC Quantities', 'Qto_StairFlightBaseQuantities and Qto_SlabBaseQuantities values stored by the exporter.', '{IfcStair,IfcStairFlight,IfcRailing}', 9, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (36, 'Whole-Stair Route, Extents and Edge Context', 'Overall stair elevations, rise, run, route length, flight and landing counts, clearance envelope, edge drops, and finishes.', '{IfcStair,IfcStairFlight,IfcRailing}', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (37, 'Flight Dimensions, Path and Clear Width', 'Flight elevations, rise, pitch, sampled clear width, walking line, and turning geometry.', '{IfcStair,IfcStairFlight,IfcRailing}', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (38, 'Risers, Treads, Nosings and Open Risers', 'Geometry-detected steps, individual riser and tread sequences, uniformity ranges, nosings, and open-riser gaps.', '{IfcStair,IfcStairFlight,IfcRailing}', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (39, 'Winders, Curved Stairs and Headroom', 'Winder depths, inner radius, minimum headroom, and the location and identity of the limiting obstruction.', '{IfcStair,IfcStairFlight,IfcRailing}', 13, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (40, 'Landing Clearance, Slope and Door Interaction', 'Clear landing dimensions and area, finished elevation, surface slope, and door-swing overlap.', '{IfcStair,IfcStairFlight,IfcRailing}', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (41, 'Claimed Stair Design and Performance Data', 'Custom or documentary claims for occupant load, required egress width, structural loads, slip resistance, and fire resistance.', '{IfcStair,IfcStairFlight,IfcRailing}', 15, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (42, 'Railing Identity, Role and Authored IFC Values', 'IfcRailing role, host and components, all Pset_RailingCommon fields, and the base length quantity.', '{IfcStair,IfcStairFlight,IfcRailing}', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (43, 'Railing Path and Position', 'Resolved rail path, length, side of travel, endpoints, slope, and distance to the walking surface.', '{IfcStair,IfcStairFlight,IfcRailing}', 17, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (44, 'Handrail Presence, Height, Continuity and Extensions', 'Handrail count, height samples and range, continuity, interruptions, start/end extensions, direction, and end returns.', '{IfcStair,IfcStairFlight,IfcRailing}', 18, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (45, 'Handrail Graspability, Clearance and Supports', 'Cross-section geometry, diameter and dimensions, edge radius, wall and overhead clearance, projections, offsets, and support spacing.', '{IfcStair,IfcStairFlight,IfcRailing}', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (46, 'Guard Height and Edge Protection', 'Guard height samples, protected and unprotected edges, and maximum fall height on the protected side.', '{IfcStair,IfcStairFlight,IfcRailing}', 20, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (47, 'Guard Openings, Spacing, Infill and Glazing', 'Bottom gap, baluster and post spacing, maximum openings, sphere tests, infill type, climbable features, and glazing panels.', '{IfcStair,IfcStairFlight,IfcRailing}', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_categories (id, name, description, target_ifc_classes, sort_order, created_at) VALUES (48, 'Claimed Railing and Guard Performance Data', 'Custom or documentary claims for structural loads, testing, durability, safety glazing, and anchor capacity.', '{IfcStair,IfcStairFlight,IfcRailing}', 22, '2026-09-30 10:43:10.201083+00');


--
-- Data for Name: rule_check_category_properties; Type: TABLE DATA; Schema: public; Owner: -
--

INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (1, 'IfcWindow', 'OverallHeight', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (2, 'IfcWindow', 'OverallWidth', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (3, 'IfcWindow', 'SpaceConnection', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (4, 'IfcWindow', 'HostType', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (5, 'IfcWindow', 'Building', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (6, 'IfcWindow', 'Storey', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (7, 'IfcWindow', 'HostCount', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (8, 'IfcWindow', 'OpeningCount', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (9, 'IfcWindow', 'HostElement', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (10, 'IfcWindow', 'OpeningElement', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (11, 'IfcWindow', 'AspectRatio', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (12, 'IfcWindow', 'HeadHeight', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (13, 'IfcWindow', 'Area', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (14, 'IfcWindow', 'Height', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (15, 'IfcWindow', 'Width', 1, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (16, 'IfcWindow', 'IsExternalConsistency', 2, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (17, 'IfcWindow', 'SmokeStop', 2, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (18, 'IfcWindow', 'FireRating', 2, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (19, 'IfcWindow', 'GlazingAreaFraction', 3, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (20, 'IfcWindow', 'SolarHeatGainTransmittance', 3, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (21, 'IfcWindow', 'SHGC', 3, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (22, 'IfcWindow', 'Infiltration', 3, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (23, 'IfcWindow', 'ThermalTransmittance', 3, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (24, 'IfcWindow', 'EgressWindowMaxSillHeight', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (25, 'IfcWindow', 'EgressWindowClearArea', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (26, 'IfcWindow', 'EgressWindowClearHeight', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (27, 'IfcWindow', 'EgressWindowClearWidth', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (28, 'IfcWindow', 'SillHeight', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (29, 'IfcWindow', 'ClearOpeningArea', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (30, 'IfcWindow', 'ClearOpeningHeight', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (31, 'IfcWindow', 'ClearOpeningWidth', 4, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (32, 'IfcWindow', 'GlassThickness3', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (33, 'IfcWindow', 'GlassThickness2', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (34, 'IfcWindow', 'GlassThickness1', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (35, 'IfcWindow', 'GlassThickness', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (36, 'IfcWindow', 'GlassLayers', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (37, 'IfcWindow', 'GlassMaterial', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (38, 'IfcWindow', 'FrameMaterial', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (39, 'IfcWindow', 'AcousticRating', 5, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (40, 'IfcWindow', 'SecurityRating', 6, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (41, 'IfcWindow', 'IsLaminated', 6, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (42, 'IfcWindow', 'IsTempered', 6, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (43, 'IfcWindow', 'IsTemperedOrLaminated', 6, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (44, 'IfcWindow', 'IsSafetyGlass', 6, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (45, 'IfcWindow', 'WindowAreaFloorRatio', 7, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (46, 'IfcWindow', 'GlazingAreaFloorRatio', 7, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (47, 'IfcWindow', 'OpenableAreaFloorRatio', 7, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (48, 'IfcWindow', 'VisibleLightTransmittance', 7, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (49, 'IfcWindow', 'GlazingArea', 7, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (50, 'IfcWindow', 'TypeAssignmentCount', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (51, 'IfcWindow', 'TypeMark', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (52, 'IfcWindow', 'TypeName', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (53, 'IfcWindow', 'WindowType', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (54, 'IfcWindow', 'PartitioningType', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (55, 'IfcWindow', 'ObjectType', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (56, 'IfcWindow', 'PredefinedType', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (57, 'IfcWindow', 'Family', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (58, 'IfcWindow', 'Mark', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (59, 'IfcWindow', 'Tag', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (60, 'IfcWindow', 'Name', 8, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (61, 'IfcWindow', 'ModelReference', 9, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (62, 'IfcWindow', 'Manufacturer', 9, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (63, 'IfcWindow', 'ClassificationSystem', 9, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (64, 'IfcWindow', 'ClassificationCode', 9, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (65, 'IfcWindow', 'Reference', 9, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (66, 'IfcWindow', 'BodyRepresentation', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (67, 'IfcWindow', 'Placement', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (68, 'IfcWindow', 'InsideWindowExtents', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (69, 'IfcWindow', 'NumericValuesValid', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (70, 'IfcWindow', 'NonDegenerateGeometry', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (71, 'IfcWindow', 'InsideOpening', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (72, 'IfcWindow', 'LocalAxesOrthogonal', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (73, 'IfcWindow', 'OrientationAzimuth', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (74, 'IfcWindow', 'HostIntersection', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (75, 'IfcWindow', 'OpeningIntersection', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (76, 'IfcWindow', 'GeometricDepth', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (77, 'IfcWindow', 'GeometricHeight', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (78, 'IfcWindow', 'GeometricWidth', 10, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (79, 'IfcWindow', 'TypeNameConsistency', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (80, 'IfcWindow', 'PerformanceValuesNonNegative', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (81, 'IfcWindow', 'GlassOpticalValuesValid', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (82, 'IfcWindow', 'KeyPropertiesConsistent', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (83, 'IfcWindow', 'InstanceTypeUValueDifference', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (84, 'IfcWindow', 'InstanceTypeAcousticMatch', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (85, 'IfcWindow', 'InstanceTypeExternalMatch', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (86, 'IfcWindow', 'InstanceTypeFireRatingMatch', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (87, 'IfcWindow', 'InstanceTypeHeightDifference', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (88, 'IfcWindow', 'InstanceTypeWidthDifference', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (89, 'IfcWindow', 'HeightDifference', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (90, 'IfcWindow', 'WidthDifference', 11, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (91, 'IfcWindow', 'RawPropertyProvenance', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (92, 'IfcWindow', 'StoreyGlobalId', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (93, 'IfcWindow', 'HostGlobalId', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (94, 'IfcWindow', 'OpeningGlobalId', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (95, 'IfcWindow', 'TypeGlobalId', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (96, 'IfcWindow', 'GlobalId', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (97, 'IfcWindow', 'AreaUnit', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (98, 'IfcWindow', 'HeightUnit', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (99, 'IfcWindow', 'WidthUnit', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (100, 'IfcWindow', 'ProjectUnits', 12, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (101, 'IfcDoor', 'FileName', 13, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (102, 'IfcDoor', 'IfcSchema', 13, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (103, 'IfcDoor', 'PlaneAngleUnit', 13, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (104, 'IfcDoor', 'AreaUnit', 13, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (105, 'IfcDoor', 'LengthUnit', 13, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (106, 'IfcDoor', 'ProjectUnits', 13, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (107, 'IfcDoor', 'TypeAssignmentCount', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (108, 'IfcDoor', 'ElementType', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (109, 'IfcDoor', 'TypeGlobalId', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (110, 'IfcDoor', 'TypeName', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (111, 'IfcDoor', 'DoorType', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (112, 'IfcDoor', 'PredefinedType', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (113, 'IfcDoor', 'Tag', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (114, 'IfcDoor', 'ObjectType', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (115, 'IfcDoor', 'Description', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (116, 'IfcDoor', 'Name', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (117, 'IfcDoor', 'GlobalId', 14, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (118, 'IfcDoor', 'Placement', 15, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (119, 'IfcDoor', 'Site', 15, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (120, 'IfcDoor', 'Building', 15, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (121, 'IfcDoor', 'StoreyElevation', 15, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (122, 'IfcDoor', 'StoreyName', 15, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (123, 'IfcDoor', 'Storey', 15, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (124, 'IfcDoor', 'ConnectedFrom', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (125, 'IfcDoor', 'ConnectedTo', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (126, 'IfcDoor', 'AdjacentSpaces', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (127, 'IfcDoor', 'SpaceConnection', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (128, 'IfcDoor', 'ConnectedSpaceCount', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (129, 'IfcDoor', 'OpeningCount', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (130, 'IfcDoor', 'HostCount', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (131, 'IfcDoor', 'HostType', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (132, 'IfcDoor', 'HostElement', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (133, 'IfcDoor', 'OpeningElement', 16, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (134, 'IfcDoor', 'BodyRepresentation', 17, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (135, 'IfcDoor', 'Area', 17, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (136, 'IfcDoor', 'Perimeter', 17, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (137, 'IfcDoor', 'Height', 17, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (138, 'IfcDoor', 'Width', 17, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (139, 'IfcDoor', 'OverallHeight', 17, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (140, 'IfcDoor', 'OverallWidth', 17, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (141, 'IfcDoor', 'OpeningDirection', 18, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (142, 'IfcDoor', 'PanelCount', 18, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (143, 'IfcDoor', 'Sizeable', 18, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (144, 'IfcDoor', 'ConstructionType', 18, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (145, 'IfcDoor', 'ParameterTakesPrecedence', 18, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (146, 'IfcDoor', 'UserDefinedOperationType', 18, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (147, 'IfcDoor', 'OperationType', 18, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (148, 'IfcDoor', 'LiningToPanelOffsetY', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (149, 'IfcDoor', 'LiningToPanelOffsetX', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (150, 'IfcDoor', 'CasingDepth', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (151, 'IfcDoor', 'CasingThickness', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (152, 'IfcDoor', 'ThresholdOffset', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (153, 'IfcDoor', 'LiningOffset', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (154, 'IfcDoor', 'TransomOffset', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (155, 'IfcDoor', 'TransomThickness', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (156, 'IfcDoor', 'ThresholdThickness', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (157, 'IfcDoor', 'ThresholdDepth', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (158, 'IfcDoor', 'LiningThickness', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (159, 'IfcDoor', 'LiningDepth', 19, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (160, 'IfcDoor', 'PanelPosition', 20, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (161, 'IfcDoor', 'PanelWidth', 20, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (162, 'IfcDoor', 'PanelOperation', 20, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (163, 'IfcDoor', 'PanelDepth', 20, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (164, 'IfcDoor', 'SmokeStop', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (165, 'IfcDoor', 'SelfClosing', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (166, 'IfcDoor', 'HasDrive', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (167, 'IfcDoor', 'FireExit', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (168, 'IfcDoor', 'HandicapAccessible', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (169, 'IfcDoor', 'GlazingAreaFraction', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (170, 'IfcDoor', 'ThermalTransmittance', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (171, 'IfcDoor', 'IsExternal', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (172, 'IfcDoor', 'Infiltration', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (173, 'IfcDoor', 'WindLoadRating', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (174, 'IfcDoor', 'MechanicalLoadRating', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (175, 'IfcDoor', 'WaterTightnessRating', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (176, 'IfcDoor', 'HygrothermalRating', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (177, 'IfcDoor', 'DurabilityRating', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (178, 'IfcDoor', 'SecurityRating', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (179, 'IfcDoor', 'AcousticRating', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (180, 'IfcDoor', 'FireRating', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (181, 'IfcDoor', 'Status', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (182, 'IfcDoor', 'Reference', 21, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (183, 'IfcDoor', 'ThermalTransmittanceWinter', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (184, 'IfcDoor', 'ThermalTransmittanceSummer', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (185, 'IfcDoor', 'ShadingCoefficient', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (186, 'IfcDoor', 'SolarHeatGainTransmittance', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (187, 'IfcDoor', 'SolarTransmittance', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (188, 'IfcDoor', 'SolarReflectance', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (189, 'IfcDoor', 'SolarAbsorption', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (190, 'IfcDoor', 'VisibleLightTransmittance', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (191, 'IfcDoor', 'VisibleLightReflectance', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (192, 'IfcDoor', 'IsWired', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (193, 'IfcDoor', 'IsCoated', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (194, 'IfcDoor', 'IsLaminated', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (195, 'IfcDoor', 'IsTempered', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (196, 'IfcDoor', 'GlassColour', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (197, 'IfcDoor', 'FillGas', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (198, 'IfcDoor', 'GlassThickness3', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (199, 'IfcDoor', 'GlassThickness2', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (200, 'IfcDoor', 'GlassThickness1', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (201, 'IfcDoor', 'GlassLayers', 22, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (202, 'IfcDoor', 'PerformanceCertificate', 23, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (203, 'IfcDoor', 'ModelReference', 23, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (204, 'IfcDoor', 'Manufacturer', 23, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (205, 'IfcDoor', 'PanelMaterial', 23, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (206, 'IfcDoor', 'FrameMaterial', 23, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (207, 'IfcDoor', 'Material', 23, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (208, 'IfcDoor', 'Document', 24, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (209, 'IfcDoor', 'ClassificationSystem', 24, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (210, 'IfcDoor', 'ClassificationCode', 24, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (211, 'IfcDoor', 'ApproachClearWidth', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (212, 'IfcDoor', 'AccessibleClearFloorArea', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (213, 'IfcDoor', 'OpeningAngle', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (214, 'IfcDoor', 'HardwareProjection', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (215, 'IfcDoor', 'EffectiveLeafWidth', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (216, 'IfcDoor', 'LeafThickness', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (217, 'IfcDoor', 'ThresholdHeight', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (218, 'IfcDoor', 'DoorClearOpeningWidth', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (219, 'IfcDoor', 'ClearOpeningArea', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (220, 'IfcDoor', 'ClearOpeningHeight', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (221, 'IfcDoor', 'ClearOpeningWidth', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (222, 'IfcDoor', 'ClearHeight', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (223, 'IfcDoor', 'ClearWidth', 25, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (224, 'IfcDoor', 'DoorOpeningFit', 26, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (225, 'IfcDoor', 'OrientationAzimuth', 26, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (226, 'IfcDoor', 'DoorSpacing', 26, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (227, 'IfcDoor', 'LatchSideClearance', 26, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (228, 'IfcDoor', 'SwingConflictLanding', 26, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (229, 'IfcDoor', 'SwingConflictObstruction', 26, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (230, 'IfcDoor', 'SwingConflictDoor', 26, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (231, 'IfcDoor', 'SwingEnvelope', 26, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (232, 'IfcRailing', 'FileName', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (233, 'IfcRailing', 'IfcSchema', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (234, 'IfcRailing', 'PlaneAngleUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (235, 'IfcRailing', 'VolumeUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (236, 'IfcRailing', 'AreaUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (237, 'IfcRailing', 'LengthUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (238, 'IfcRailing', 'ProjectUnits', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (239, 'IfcStairFlight', 'FileName', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (240, 'IfcStairFlight', 'IfcSchema', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (241, 'IfcStairFlight', 'PlaneAngleUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (242, 'IfcStairFlight', 'VolumeUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (243, 'IfcStairFlight', 'AreaUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (244, 'IfcStairFlight', 'LengthUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (245, 'IfcStairFlight', 'ProjectUnits', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (246, 'IfcStair', 'FileName', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (247, 'IfcStair', 'IfcSchema', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (248, 'IfcStair', 'PlaneAngleUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (249, 'IfcStair', 'VolumeUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (250, 'IfcStair', 'AreaUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (251, 'IfcStair', 'LengthUnit', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (252, 'IfcStair', 'ProjectUnits', 27, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (253, 'IfcRailing', 'ElementType', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (254, 'IfcRailing', 'TypeGlobalId', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (255, 'IfcRailing', 'TypeName', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (256, 'IfcRailing', 'Tag', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (257, 'IfcRailing', 'ObjectType', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (258, 'IfcRailing', 'Description', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (259, 'IfcRailing', 'Name', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (260, 'IfcRailing', 'GlobalId', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (261, 'IfcStairFlight', 'ElementType', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (262, 'IfcStairFlight', 'TypeGlobalId', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (263, 'IfcStairFlight', 'TypeName', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (264, 'IfcStairFlight', 'Tag', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (265, 'IfcStairFlight', 'ObjectType', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (266, 'IfcStairFlight', 'Description', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (267, 'IfcStairFlight', 'Name', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (268, 'IfcStairFlight', 'GlobalId', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (269, 'IfcStair', 'ElementType', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (270, 'IfcStair', 'TypeGlobalId', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (271, 'IfcStair', 'TypeName', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (272, 'IfcStair', 'Tag', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (273, 'IfcStair', 'ObjectType', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (274, 'IfcStair', 'Description', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (275, 'IfcStair', 'Name', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (276, 'IfcStair', 'GlobalId', 28, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (277, 'IfcRailing', 'ServedStoreys', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (278, 'IfcRailing', 'Placement', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (279, 'IfcRailing', 'Site', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (280, 'IfcRailing', 'Building', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (281, 'IfcRailing', 'StoreyElevation', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (282, 'IfcRailing', 'StoreyName', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (283, 'IfcRailing', 'Storey', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (284, 'IfcStairFlight', 'ServedStoreys', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (285, 'IfcStairFlight', 'Placement', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (286, 'IfcStairFlight', 'Site', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (287, 'IfcStairFlight', 'Building', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (288, 'IfcStairFlight', 'StoreyElevation', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (289, 'IfcStairFlight', 'StoreyName', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (290, 'IfcStairFlight', 'Storey', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (291, 'IfcStair', 'ServedStoreys', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (292, 'IfcStair', 'Placement', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (293, 'IfcStair', 'Site', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (294, 'IfcStair', 'Building', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (295, 'IfcStair', 'StoreyElevation', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (296, 'IfcStair', 'StoreyName', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (297, 'IfcStair', 'Storey', 29, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (298, 'IfcRailing', 'Document', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (299, 'IfcRailing', 'ClassificationCode', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (300, 'IfcRailing', 'ConnectedElements', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (301, 'IfcRailing', 'AggregateParent', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (302, 'IfcRailing', 'BodyRepresentation', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (303, 'IfcStairFlight', 'Document', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (304, 'IfcStairFlight', 'ClassificationCode', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (305, 'IfcStairFlight', 'ConnectedElements', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (306, 'IfcStairFlight', 'AggregateParent', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (307, 'IfcStairFlight', 'BodyRepresentation', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (308, 'IfcStair', 'Document', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (309, 'IfcStair', 'ClassificationCode', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (310, 'IfcStair', 'ConnectedElements', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (311, 'IfcStair', 'AggregateParent', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (312, 'IfcStair', 'BodyRepresentation', 30, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (313, 'IfcRailing', 'PerformanceCertificate', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (314, 'IfcRailing', 'ModelReference', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (315, 'IfcRailing', 'Manufacturer', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (316, 'IfcRailing', 'Material', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (317, 'IfcStairFlight', 'PerformanceCertificate', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (318, 'IfcStairFlight', 'ModelReference', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (319, 'IfcStairFlight', 'Manufacturer', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (320, 'IfcStairFlight', 'Material', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (321, 'IfcStair', 'PerformanceCertificate', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (322, 'IfcStair', 'ModelReference', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (323, 'IfcStair', 'Manufacturer', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (324, 'IfcStair', 'Material', 31, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (325, 'IfcStairFlight', 'ShapeType', 32, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (326, 'IfcStairFlight', 'ComponentCounts', 32, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (327, 'IfcStairFlight', 'IsAssembly', 32, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (328, 'IfcStairFlight', 'PredefinedType', 32, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (329, 'IfcStair', 'ShapeType', 32, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (330, 'IfcStair', 'ComponentCounts', 32, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (331, 'IfcStair', 'IsAssembly', 32, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (332, 'IfcStair', 'PredefinedType', 32, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (333, 'IfcStair', 'FireExit', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (334, 'IfcStair', 'FireRating', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (335, 'IfcStair', 'LoadBearing', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (336, 'IfcStair', 'ThermalTransmittance', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (337, 'IfcStair', 'IsExternal', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (338, 'IfcStair', 'HasNonSkidSurface', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (339, 'IfcStair', 'HandicapAccessible', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (340, 'IfcStair', 'RequiredHeadroom', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (341, 'IfcStair', 'WaistThickness', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (342, 'IfcStair', 'TreadLengthAtInnerSide', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (343, 'IfcStair', 'TreadLengthAtOffset', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (344, 'IfcStair', 'WalkingLineOffset', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (345, 'IfcStair', 'NosingLength', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (346, 'IfcStair', 'TreadLength', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (347, 'IfcStair', 'RiserHeight', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (348, 'IfcStair', 'NumberOfTreads', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (349, 'IfcStair', 'NumberOfRiser', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (350, 'IfcStair', 'Status', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (351, 'IfcStair', 'Reference', 33, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (352, 'IfcStairFlight', 'FireRating', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (353, 'IfcStairFlight', 'IsExternal', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (354, 'IfcStairFlight', 'HasNonSkidSurface', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (355, 'IfcStairFlight', 'HandicapAccessible', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (356, 'IfcStairFlight', 'WaistThickness', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (357, 'IfcStairFlight', 'TreadLengthAtInnerSide', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (358, 'IfcStairFlight', 'TreadLengthAtOffset', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (359, 'IfcStairFlight', 'WalkingLineOffset', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (360, 'IfcStairFlight', 'NosingLength', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (361, 'IfcStairFlight', 'TreadLength', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (362, 'IfcStairFlight', 'RiserHeight', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (363, 'IfcStairFlight', 'NumberOfTreads', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (364, 'IfcStairFlight', 'NumberOfRiser', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (365, 'IfcStairFlight', 'Status', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (366, 'IfcStairFlight', 'Reference', 34, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (367, 'IfcStairFlight', 'NetVolume', 35, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (368, 'IfcStairFlight', 'GrossVolume', 35, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (369, 'IfcStairFlight', 'Length', 35, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (370, 'IfcStair', 'SurfaceFinish', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (371, 'IfcStair', 'EdgeDropHeight', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (372, 'IfcStair', 'ClearanceEnvelope', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (373, 'IfcStair', 'LandingCount', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (374, 'IfcStair', 'FlightCount', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (375, 'IfcStair', 'WalkingPathLength', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (376, 'IfcStair', 'HorizontalRun', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (377, 'IfcStair', 'TotalRise', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (378, 'IfcStair', 'UpperElevation', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (379, 'IfcStair', 'LowerElevation', 36, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (380, 'IfcStairFlight', 'TurnAngle', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (381, 'IfcStairFlight', 'WalkingLine', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (382, 'IfcStairFlight', 'Pitch', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (383, 'IfcStairFlight', 'PitchAngle', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (384, 'IfcStairFlight', 'EndElevation', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (385, 'IfcStairFlight', 'StartElevation', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (386, 'IfcStairFlight', 'TotalRise', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (387, 'IfcStairFlight', 'FlightHeight', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (388, 'IfcStairFlight', 'MinClearWidth', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (389, 'IfcStairFlight', 'ClearWidth', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (390, 'IfcStairFlight', 'Width', 37, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (391, 'IfcStairFlight', 'OpenRiserGap', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (392, 'IfcStairFlight', 'NosingProjection', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (393, 'IfcStairFlight', 'NosingDepth', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (394, 'IfcStairFlight', 'Nosing', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (395, 'IfcStairFlight', 'TreadDepthRange', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (396, 'IfcStairFlight', 'TreadDepthMax', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (397, 'IfcStairFlight', 'TreadDepthMin', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (398, 'IfcStairFlight', 'TreadRun', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (399, 'IfcStairFlight', 'TreadDepth', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (400, 'IfcStairFlight', 'RiserHeightRange', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (401, 'IfcStairFlight', 'RiserHeightMax', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (402, 'IfcStairFlight', 'RiserHeightMin', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (403, 'IfcStairFlight', 'RiserHeightType', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (404, 'IfcStairFlight', 'RiserType', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (405, 'IfcStairFlight', 'Riser', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (406, 'IfcStairFlight', 'StepCount', 38, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (407, 'IfcStairFlight', 'HeadroomLimit', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (408, 'IfcStairFlight', 'RequiredHeadroom', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (409, 'IfcStairFlight', 'MinHeadroom', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (410, 'IfcStairFlight', 'HeadroomClearance', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (411, 'IfcStairFlight', 'Headroom', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (412, 'IfcStairFlight', 'InnerRadius', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (413, 'IfcStairFlight', 'WinderTreadDepthWalkline', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (414, 'IfcStairFlight', 'WinderTreadDepthInner', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (415, 'IfcStairFlight', 'WinderTreadDepth', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (416, 'IfcStairFlight', 'WinderSetSeparation', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (417, 'IfcStairFlight', 'WinderTurnAngle', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (418, 'IfcStairFlight', 'IndividualWinderAngle', 39, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (419, 'IfcStairFlight', 'DoorSwingOverlap', 40, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (420, 'IfcStairFlight', 'LandingSlope', 40, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (421, 'IfcStairFlight', 'LandingElevation', 40, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (422, 'IfcStairFlight', 'LandingClearArea', 40, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (423, 'IfcStairFlight', 'LandingClearLength', 40, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (424, 'IfcStairFlight', 'LandingClearWidth', 40, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (425, 'IfcStair', 'FireResistanceMinutes', 41, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (426, 'IfcStair', 'SlipResistanceClass', 41, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (427, 'IfcStair', 'ConcentratedLoad', 41, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (428, 'IfcStair', 'LiveLoad', 41, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (429, 'IfcStair', 'DesignEgressWidth', 41, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (430, 'IfcStair', 'OccupantLoad', 41, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (431, 'IfcRailing', 'Length', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (432, 'IfcRailing', 'IsExternal', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (433, 'IfcRailing', 'Diameter', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (434, 'IfcRailing', 'Height', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (435, 'IfcRailing', 'Status', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (436, 'IfcRailing', 'Reference', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (437, 'IfcRailing', 'Components', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (438, 'IfcRailing', 'HostElement', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (439, 'IfcRailing', 'RailingRole', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (440, 'IfcRailing', 'PredefinedType', 42, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (441, 'IfcRailing', 'DistanceToWalkingSurface', 43, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (442, 'IfcRailing', 'RailingSlope', 43, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (443, 'IfcRailing', 'StartEndPoints', 43, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (444, 'IfcRailing', 'SideOfTravel', 43, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (445, 'IfcRailing', 'PathLength', 43, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (446, 'IfcRailing', 'HandrailEndReturn', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (447, 'IfcRailing', 'HandrailExtensionDirection', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (448, 'IfcRailing', 'HandrailEndExtension', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (449, 'IfcRailing', 'HandrailStartExtension', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (450, 'IfcRailing', 'HandrailExtension', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (451, 'IfcRailing', 'HandrailGaps', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (452, 'IfcRailing', 'HandrailContinuity', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (453, 'IfcRailing', 'HandrailHeightRange', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (454, 'IfcRailing', 'MaxHandrailHeight', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (455, 'IfcRailing', 'MinHandrailHeight', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (456, 'IfcRailing', 'HandrailHeight', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (457, 'IfcRailing', 'HandrailCount', 44, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (458, 'IfcRailing', 'SupportSpacing', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (459, 'IfcRailing', 'HandrailOffset', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (460, 'IfcRailing', 'HandrailProjection', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (461, 'IfcRailing', 'HandrailOverheadClearance', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (462, 'IfcRailing', 'HandrailWallClearance', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (463, 'IfcRailing', 'HandrailEdgeRadius', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (464, 'IfcRailing', 'HandrailPerimeter', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (465, 'IfcRailing', 'HandrailMaxDimension', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (466, 'IfcRailing', 'HandrailMinDimension', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (467, 'IfcRailing', 'GripDiameter', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (468, 'IfcRailing', 'HandrailDiameter', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (469, 'IfcRailing', 'HandrailProfile', 45, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (470, 'IfcRailing', 'FallHeight', 46, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (471, 'IfcRailing', 'UnprotectedEdges', 46, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (472, 'IfcRailing', 'ProtectedEdgeLength', 46, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (473, 'IfcRailing', 'MaxGuardHeight', 46, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (474, 'IfcRailing', 'MinGuardHeight', 46, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (475, 'IfcRailing', 'GuardHeight', 46, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (476, 'IfcRailing', 'GlazingPanel', 47, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (477, 'IfcRailing', 'ClimbableFeatures', 47, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (478, 'IfcRailing', 'InfillType', 47, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (479, 'IfcRailing', 'PostSpacing', 47, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (480, 'IfcRailing', 'SphereTest', 47, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (481, 'IfcRailing', 'MaxClearOpening', 47, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (482, 'IfcRailing', 'BalusterSpacing', 47, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (483, 'IfcRailing', 'GuardOpening', 47, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (484, 'IfcRailing', 'BottomGap', 47, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (485, 'IfcRailing', 'AnchorCapacity', 48, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (486, 'IfcRailing', 'SafetyGlazingClass', 48, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (487, 'IfcRailing', 'CorrosionClass', 48, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (488, 'IfcRailing', 'TestReport', 48, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (489, 'IfcRailing', 'TestStandard', 48, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (490, 'IfcRailing', 'InfillLoad', 48, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (491, 'IfcRailing', 'DesignPointLoad', 48, '2026-09-30 10:43:10.201083+00');
INSERT INTO public.rule_check_category_properties (id, target_ifc_class, property_name, check_category_id, created_at) VALUES (492, 'IfcRailing', 'DesignLineLoad', 48, '2026-09-30 10:43:10.201083+00');


--
-- Name: role_permissions_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.role_permissions_id_seq', 6, true);


--
-- Name: rule_check_categories_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.rule_check_categories_id_seq', 48, true);


--
-- Name: rule_check_category_properties_id_seq; Type: SEQUENCE SET; Schema: public; Owner: -
--

SELECT pg_catalog.setval('public.rule_check_category_properties_id_seq', 492, true);


--
-- PostgreSQL database dump complete
--


