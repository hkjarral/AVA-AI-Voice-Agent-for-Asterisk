INSERT INTO agents (id, slug, display_name, provider, greeting, prompt, extra_json, is_active, is_default, created_at, updated_at)
VALUES ('909a7fc7-1641-5cf6-b9ab-a63204f60133', 'entry_desk', 'Entry Desk', 'desk_voice', NULL, '', '{}', 1, 1, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');

INSERT INTO agents (id, slug, display_name, provider, greeting, prompt, extra_json, is_active, is_default, created_at, updated_at)
VALUES ('469ba23f-5b82-5ea8-a7fa-3b64494ecf9a', 'tour_start', 'Tour Start', 'guide_voice', NULL, '', '{}', 1, 0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');

INSERT INTO agents (id, slug, display_name, provider, greeting, prompt, extra_json, is_active, is_default, created_at, updated_at)
VALUES ('f2e52b14-1f53-5d36-a547-0a8245e8eac4', 'tour_questions', 'Tour Questions', 'guide_voice', 'What would you like to know about the tour?', '', '{}', 1, 0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');

INSERT INTO agents (id, slug, display_name, provider, greeting, prompt, extra_json, is_active, is_default, created_at, updated_at)
VALUES ('238370e3-e951-552d-befc-4ee26d575047', 'quiet_room', 'Quiet Room', 'desk_voice', NULL, 'Give directions to the quiet room.', '{}', 1, 0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');

INSERT INTO agents (id, slug, display_name, provider, greeting, prompt, extra_json, is_active, is_default, created_at, updated_at)
VALUES ('d3648a1a-43ae-512b-927b-9f480ab58e44', 'offline_tour', 'Offline Tour', '', NULL, '', '{"pipeline": "offline_tour"}', 1, 0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
