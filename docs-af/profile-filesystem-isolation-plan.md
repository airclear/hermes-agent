# Profile Filesystem Isolation Plan

## Goal

Limit each Hermes profile's file access to its own profile directory:

```text
~/.hermes/profiles/<profile-name>/
```

At minimum, enforce this for Hermes file tools:

```text
read_file
search_files
write_file
patch
```

For hard isolation, also address:

```text
terminal
execute_code
plugins and subprocesses
```

## Layer 1: File Tool Sandbox

Add configuration:

```yaml
security:
  filesystem_read_root: profile
  filesystem_write_root: profile
```

Semantics:

```text
false / empty  unrestricted
profile        current get_hermes_home()
/custom/path   explicit directory
```

Implementation points:

- Add helpers in `agent/file_safety.py`:
  - `get_safe_read_root()`
  - `is_read_denied(path)`
  - Extend or mirror existing `HERMES_WRITE_SAFE_ROOT` behavior for config-backed writes.
- Enforce the checks in `tools/file_tools.py`:
  - `read_file_tool`
  - `search_tool`
  - `write_file_tool`
  - `patch_tool`
- Resolve paths before checking the boundary so `../` traversal and symlink escapes are blocked.

Success criteria:

```text
read_file("/etc/passwd") -> Access denied
read_file("$HERMES_HOME/config.yaml") -> allowed
search_files(path="/") -> Access denied
patch/write outside profile -> Access denied
```

## Layer 2: Config Bridge

Add defaults in `hermes_cli/config.py`:

```yaml
security:
  filesystem_read_root: false
  filesystem_write_root: false
```

Support environment variable overrides:

```text
HERMES_READ_SAFE_ROOT
HERMES_WRITE_SAFE_ROOT
```

Recommended precedence:

```text
env var > config.yaml > unrestricted
```

Resolve `profile` at runtime. Do not persist it as an absolute path, because switching profiles must switch the effective root.

## Layer 3: Profile Defaults

Conservative rollout:

- Keep existing behavior by default.
- Provide an opt-in strict mode.

Strict mode can write:

```yaml
security:
  filesystem_read_root: profile
  filesystem_write_root: profile
terminal:
  cwd: "{profile}/workspace"
```

This avoids breaking the current workflow where profiles manage config/state while users work in external project checkouts.

## Layer 4: Terminal And Execute Code Isolation

File tool checks cannot block shell commands such as:

```bash
cat /etc/passwd
cat ~/.ssh/id_rsa
```

For real profile-level isolation, terminal execution must run in an OS/container sandbox.

Recommended Docker shape:

```yaml
terminal:
  backend: docker
  docker_volumes:
    - "$HERMES_HOME:/workspace"
  cwd: /workspace
```

Do not mount host directories such as `/Users`, project roots, `~/.ssh`, or credential directories.

The local backend cannot provide reliable filesystem isolation. Command scanning is not sufficient security. Use Docker, Daytona, Vercel sandbox, chroot, macOS sandboxing, or another OS/container boundary when shell-level isolation is required.

## Layer 5: Plugins And Subprocesses

Plugins can bypass file tools if they directly use Python `open()` or spawn subprocesses.

Short-term approach:

- Document that plugins must call `agent.file_safety.is_read_denied()` before reading user-controlled paths.
- Add helper APIs to make compliant plugins easy to write.

Long-term approach:

- Run high-risk plugins in an isolated process or container.
- Only mount the active profile directory into that execution environment.

## Test Plan

Unit tests for `agent/file_safety.py`:

```text
profile root resolves to active HERMES_HOME
false/off/none disables restriction
symlink pointing outside root is denied
../ traversal outside root is denied
```

Unit tests for `tools/file_tools.py`:

```text
read_file outside root is denied and does not call FileOperations
search_files outside root is denied
write_file outside root is denied
patch add/update/delete outside root is denied
```

Integration test:

```text
HERMES_HOME=/tmp/hermes/profiles/a
security.filesystem_read_root=profile

read_file /tmp/hermes/profiles/a/config.yaml -> allowed
read_file /tmp/hermes/profiles/b/config.yaml -> denied
read_file /etc/hosts -> denied
```

Docker terminal isolation test:

```text
terminal("ls /workspace") -> allowed
terminal("cat /etc/passwd") -> container passwd, not host passwd
terminal("cat /host/path") -> does not exist
```

## Rollout Order

1. Add file tool read/write root checks.
2. Add `security.filesystem_read_root` and `security.filesystem_write_root`.
3. Add an opt-in strict profile isolation mode to profile creation/switching.
4. Document that file tool limits are not terminal shell sandboxing.
5. Add Docker/Daytona terminal isolation templates for strict profiles.
