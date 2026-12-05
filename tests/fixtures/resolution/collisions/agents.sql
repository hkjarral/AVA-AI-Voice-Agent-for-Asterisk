INSERT INTO agents (id, slug, display_name, provider, greeting, prompt, extra_json, is_active, is_default, created_at, updated_at)
VALUES ('a079ff59-c423-58b9-b15e-cf3c5018ba91', 'front_desk', 'Reception', 'desk_voice', 'Welcome to the main desk.', 'Describe the main exhibition entrance.', '{}', 1, 1, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');

INSERT INTO agents (id, slug, display_name, provider, greeting, prompt, extra_json, is_active, is_default, created_at, updated_at)
VALUES ('3ef5c66e-7966-5494-be04-97cb23bbec33', 'annex', 'front_desk', 'desk_voice', 'Welcome to the annex.', 'Describe the annex entrance.', '{}', 1, 0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');

INSERT INTO agents (id, slug, display_name, provider, greeting, prompt, extra_json, is_active, is_default, created_at, updated_at)
VALUES ('19e3414a-8b87-54bd-bc8d-caf008de7536', 'off_duty', 'Off Duty', 'desk_voice', 'This desk is closed.', 'Describe the closed desk.', '{}', 0, 0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
