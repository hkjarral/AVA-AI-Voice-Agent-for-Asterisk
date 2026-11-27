package main

import "testing"

func TestIntroducingPhoneTrustAlsoRecreatesAdminAndEngine(t *testing.T) {
	old := "services:\n  ai_engine:\n    volumes:\n      - engine_trust:/var/lib/ava-engine-trust:ro\n  admin_ui:\n    volumes:\n      - engine_trust:/var/lib/ava-engine-trust:rw\n"
	next := "services:\n  ai_engine:\n    volumes:\n      - engine_trust:/var/lib/ava-engine-trust:ro\n      - engine_phone_private:/var/lib/ava-engine-private:rw\n      - phone_trust:/var/lib/ava-phone-trust:rw\n  admin_ui:\n    volumes:\n      - engine_trust:/var/lib/ava-engine-trust:rw\n      - phone_trust:/var/lib/ava-phone-trust:ro\n"
	base := "1111111111111111111111111111111111111111"
	target := "2222222222222222222222222222222222222222"
	prior := readComposeForPairingUpdate
	t.Cleanup(func() { readComposeForPairingUpdate = prior })
	readComposeForPairingUpdate = func(_ string, revision string) (string, error) {
		if revision == base {
			return old, nil
		}
		return next, nil
	}
	changed, err := detectPairingTransition("", base, target)
	if !changed || err != nil {
		t.Fatalf("second trust volume must trigger both services, got %v %v", changed, err)
	}
	changed, err = detectPairingTransition("", target, target)
	if changed || err != nil {
		t.Fatalf("ordinary update must keep existing owner scope, got %v %v", changed, err)
	}
}
