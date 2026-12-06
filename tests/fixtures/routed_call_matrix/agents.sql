INSERT INTO agents
  (id, slug, display_name, provider, greeting, prompt, extra_json, is_active, is_default, created_at, updated_at)
VALUES
  ('6ad4a886-25ea-44ea-a137-44ed7a057755', 'inherited_desk', 'Inherited Desk', 'desk_voice',
   NULL, '', '{}', 1, 1, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
  ('73ec93aa-a236-4074-98c3-fa6ebfdf162c', 'personal_desk', 'Personal Desk', 'desk_voice',
   'Agent welcomes {caller_name} at {caller_number}. Keep {gallery_code}.',
   'Agent answers {caller_name} on {call_direction}. Keep {gallery_code}.',
   '{}', 1, 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
