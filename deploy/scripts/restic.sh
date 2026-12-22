#!/usr/bin/env bash
# restic_ helper, sourced by backup.sh and restore_test.sh after lib.sh and the
# repository settings (RESTIC_PASSWORD, RESTIC_REPOSITORY) are in place.

# Run restic in its pinned container. Secrets pass as `-e NAME` (value from this process's
# environment), so they never appear on a command line. Extra mounts in RESTIC_MOUNTS.
restic_() {
	mkdir -p "$FINANCE_STATE_DIR/restic-cache"
	local args=(run --rm -i --user "$(id -u):$(id -g)" --network "${RESTIC_NETWORK:-bridge}"
		-e RESTIC_PASSWORD -e RESTIC_REPOSITORY -e RESTIC_CACHE_DIR=/cache
		-v "$FINANCE_STATE_DIR/restic-cache:/cache")
	if [[ "$RESTIC_REPOSITORY" == /* ]]; then
		args+=(-v "$RESTIC_REPOSITORY:$RESTIC_REPOSITORY")  # local repository (tests)
	else
		args+=(-e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY)
	fi
	(
		export AWS_ACCESS_KEY_ID=${R2_ACCESS_KEY_ID:-} AWS_SECRET_ACCESS_KEY=${R2_SECRET_ACCESS_KEY:-}
		# shellcheck disable=SC2086 # RESTIC_MOUNTS is a list of -v options
		docker "${args[@]}" ${RESTIC_MOUNTS:-} "$RESTIC_IMAGE" "$@"
	)
}
