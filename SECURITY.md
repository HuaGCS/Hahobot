# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in hahobot, please report it by:

1. **DO NOT** open a public GitHub issue
2. Create a private security advisory on GitHub (Security → Advisories → "Report a vulnerability") — do not email personal addresses
3. Include:
   - Description of the vulnerability
   - Steps to reproduce
   - Potential impact
   - Suggested fix (if any)

We aim to respond to security reports within 48 hours.

## Security Best Practices

### 1. API Key Management

**CRITICAL**: Never commit API keys to version control.

```bash
# ✅ Good: Store in config file with restricted permissions
chmod 600 ~/.hahobot/config.json

# ❌ Bad: Hardcoding keys in code or committing them
```

**Recommendations:**
- Store API keys in `~/.hahobot/config.json`. Config saves, including plugin onboarding and
  admin edits, apply a POSIX mode mask of `0600` to the temporary file before atomic replacement.
  Existing owner-only modes such as `0400` survive replacement.
- Consider using environment variables for sensitive keys
- Keys loaded from provider config are passed directly to the selected SDK client; Hahobot does
  not publish them into process-global environment variables for other providers or child processes
- Use OS keyring/credential manager for production deployments
- Rotate API keys regularly
- Use separate API keys for development and production

### 2. Channel Access Control

**IMPORTANT**: Always configure `allowFrom` lists for production use.

```json
{
  "channels": {
    "telegram": {
      "enabled": true,
      "token": "YOUR_BOT_TOKEN",
      "allowFrom": ["123456789", "987654321"]
    },
    "whatsapp": {
      "enabled": true,
      "allowFrom": ["+1234567890"]
    }
  }
}
```

**Security Notes:**
- In `v0.1.4.post3` and earlier, an empty `allowFrom` allowed all users. Since `v0.1.4.post4`, empty `allowFrom` denies all access by default — set `["*"]` to explicitly allow everyone.
- Get your Telegram user ID from `@userinfobot`
- Use full phone numbers with country code for WhatsApp
- Email polling checks bot-owned addresses, optional SPF/DKIM mailbox policy, and `allowFrom`
  against IMAP headers before downloading a message body or attachment. SPF/DKIM policy reads only
  the nearest `Authentication-Results` field, ignores result-like text inside quoted reasons or
  nested comments, requires an exact identity-domain match with `From`, and treats explicit DMARC
  failure as rejection. It does **not** perform cryptographic verification: use it only with a
  receiving service that strips forged authentication headers. `allowFrom` remains a header filter,
  not proof of the sender's mailbox identity. Missing, duplicate, group-form, or malformed `From`
  headers fail closed. IMAP sockets have a 30-second network timeout; stop/restart serializes
  in-flight polls and shields complete publication of already-committed batches. Rejected UIDs are
  remembered for the current process, while the normal `BaseChannel` authorization check remains
  defense in depth.
- Telegram startup raises only credential-redacted terminal exceptions, and its polling/handler
  logs apply the same bot-token and proxy-userinfo filter. Hahobot also raises the minimum log level
  for PTB Bot and HTTPX request loggers while Telegram is active, because their verbose records can
  otherwise contain the Bot API token in request URLs. Stop/restart joins the complete supervisor
  owner before returning so an old watchdog cannot overlap a replacement run.
- Telegram, Feishu, Weixin, QQ, WeCom and DingTalk authorize the platform sender before
  attachment downloads, transcription, reactions, typing or reply-context writes. DingTalk
  still acknowledges receipt to its stream transport when it discards a message.
- Built-in channel uploads read local regular files from the active workspace's `out/`.
  Keep files intended for recipients there. Canonical paths enforce the delivery boundary
  independently of the file-tool sandbox. The WhatsApp bridge verifies its own delivery roots
  on every local read. A standalone bridge defaults to `workspace/out` beside `AUTH_DIR`;
  `BRIDGE_MEDIA_ROOTS` accepts a JSON array of absolute paths configured by its operator.
  Restart separately managed bridges after upgrading and after changing their delivery roots.
- DingTalk attachment fetches and Weixin external download URLs use the configured network
  address policy at each redirect. The direct media fetch uses its own client without channel
  credentials. DingTalk and WhatsApp confine received files to their media directories.
- Xiaoyi verifies the WSS peer certificate for DNS names and IP literals. Weixin encrypts
  media before requesting an upload and fails the attachment if local encryption is unavailable.
  Weixin account state and Matrix session credentials use atomic replacement with POSIX
  permissions capped at `0600`.
- Review access logs regularly for unauthorized access attempts

### 3. Shell Command Execution

The `exec` tool can execute shell commands. While dangerous command patterns are blocked, you should:

- ✅ **Enable the bwrap sandbox** (`"tools.exec.sandbox": "bwrap"`) for kernel-level isolation (Linux only)
- ✅ Review all tool usage in agent logs
- ✅ Understand what commands the agent is running
- ✅ Use a dedicated user account with limited privileges
- ✅ Never run hahobot as root
- ❌ Don't disable security checks
- ❌ Don't run on systems with sensitive data without careful review

**Exec sandbox (bwrap):**

On Linux, set `"tools.exec.sandbox": "bwrap"` to wrap every shell command in a [bubblewrap](https://github.com/containers/bubblewrap) sandbox. This uses Linux kernel namespaces to restrict what the process can see:

- Workspace directory → **read-write** (agent works normally)
- Media directory → **read-only** for sandbox commands and workspace-restricted file tools,
  including when the operator places it inside the workspace
- System directories (`/usr`, `/bin`, `/lib`) → **read-only** (commands still work)
- The normal workspace's sibling `config.json` stays outside the sandbox's filesystem view.
  Set the writable workspace to a dedicated directory below the filesystem root.
- Hahobot launches bubblewrap directly, isolates PID and IPC, clears the environment and sets
  the sandbox's home, system path, locale and terminal. Explicit `tools.exec.allowedEnvKeys`
  and `pathAppend` still apply inside the sandbox. Network access remains available.

Requires `bwrap` installed (`apt install bubblewrap`). The Docker image includes bubblewrap. The default Compose services drop all Linux capabilities. Operators enabling the gateway sandbox can apply `docker-compose.bwrap.yml` to grant its gateway service SYS_ADMIN and relax its seccomp and AppArmor profiles. **Not available on macOS or Windows** — bubblewrap depends on Linux kernel namespaces.

Enabling the sandbox also automatically activates `restrictToWorkspace` for file tools.

**Blocked patterns:**
- `rm -rf /` - Root filesystem deletion
- Fork bombs
- Filesystem formatting (`mkfs.*`)
- Raw disk writes
- Other destructive operations

### 4. File System Access

File operations have path traversal protection, but:

- Recursive `glob` / `grep` scans do not follow directory symlinks, skip special files, run outside
  the event loop, and return after 500,000 visited paths or a 30-second wall-clock boundary. At most
  four daemon workers may remain in non-cooperative filesystem/regex operations; later searches
  fail fast until a slot is released. Grep also uses per-match engine timeouts, concurrent matching,
  and a 10,000-character pattern cap to bound pathological backtracking. These resource budgets
  reduce denial-of-service risk but are not a filesystem sandbox.
- ✅ Enable `restrictToWorkspace` or the bwrap sandbox to confine file access
- ✅ Run hahobot with a dedicated user account
- ✅ Use filesystem permissions to protect sensitive directories
- ✅ Regularly audit file operations in logs
- ❌ Don't give unrestricted access to sensitive files

### 5. Network Security

**API Calls:**
- All external API calls use HTTPS by default
- Timeouts are configured to prevent hanging requests
- Provider `Retry-After` hints are bounded at 60 seconds: oversized/non-finite positive hints stop
  standard retries, while explicit persistent recovery caps each wait at that boundary.
- Consider using a firewall to restrict outbound connections if needed

**Model/user-selected WebFetch URLs:**
- Direct fetches validate every redirect hop against the SSRF policy and pin validated DNS when no
  explicit proxy is configured.
- A URL with userinfo or a credential-like query parameter, or a redirect chain that encounters
  one, is never delegated to the third-party Jina reader. Fetch errors log only the URL
  origin, and fragments are stripped before an eligible Jina request.
- Secrets embedded in URL paths cannot be detected reliably. Do not give `web_fetch` URLs whose
  path itself is a credential or webhook token.

**OpenAI-compatible API server (`hahobot serve`):**
- Binds to `127.0.0.1` by default (local-only). Set `api.authKey` to require
  `Authorization: Bearer <authKey>` on every request (the `/health` probe stays open).
- Must set `api.authKey` when binding to a wildcard address (`0.0.0.0` or `::`);
  otherwise startup fails to prevent unauthenticated network access.

**Gateway admin & chat WebUI:**
- The built-in admin page (`/admin`) and the chat WebUI (`/app`) are disabled by default. Both are
  unreachable (`404`) unless `gateway.admin` is enabled with a non-empty `authKey`; the WebUI shares
  the admin login session (there is no separate WebUI credential) and its chat WebSocket (`/app/ws`)
  rejects unauthenticated connections with `401`.
- Admin and WebUI POST forms require a signed `csrf_token` bound to the session. The public
  login form binds its token to a separate browser nonce. Clients submitting multipart audio
  send the page token in `X-CSRF-Token`. Browser POST and WebSocket requests with an `Origin`
  header must match the public scheme, host and port. A loopback TLS proxy must preserve the
  external `Host` and overwrite `X-Forwarded-Proto` with `https`; direct TLS also sets Secure cookies.
  Login issues `hahobot_*` cookies and expires the legacy `nanobot_*` names.
- Admin, WebUI and browser status responses set `nosniff`, deny framing and use a same-origin
  referrer policy. Local chat media also receives a sandboxed content policy. Only PNG, JPEG,
  GIF, WebP and BMP render inline. SVG, HTML and other local artifacts are downloads.
- Voice transcription bounds both field content (25 MiB total) and the complete multipart body
  (25 MiB + 64 KiB, at most 16 parts), including uploads without a Content-Length. Oversized
  requests return `413`, malformed multipart returns `400`, and staged files are removed before
  returning. Authentication failures return JSON with `401`.
- External channel attachment downloads using the shared fetcher have a 32 MiB content limit
  and a 30-second total deadline covering DNS, redirects and reads. The client negotiates gzip
  or identity encoding and bounds both compressed and decoded payload sizes.
- The persona editor validates all inputs before replacing files and restores earlier edits
  if a subsequent file operation fails. Correcting an invalid scene template incurs no additional
  image-generation call.
- The config page's model picker (`GET /admin/config/models`, admin-authenticated) fetches the model
  list from a **configured** provider's `/models` endpoint. The target host comes from the
  operator-set provider `apiBase` (never from request input — the request only selects *which*
  configured provider), so a private/LAN provider base is intentionally reachable. This mirrors the
  MCP rule of trusting the operator-configured host rather than the model-chosen-URL WebFetch policy.

**MCP servers:**
- MCP server URLs may embed credentials (`https://user:token@host/sse` or a `?token=`
  query). Such URLs are redacted (origin only, path masked) before being written to logs.

**ClawHub subprocesses:**
- `/skill install`, `list`, and `update` run `npx clawhub@latest` with a fixed minimal environment
  and a random owner-only npm cache. Unrelated provider/API keys, auth tokens, arbitrary parent
  variables, and loader-injection variables are not copied directly; platform essentials plus
  explicit proxy, CA, npm registry, and standard ClawHub config locations are preserved.
- Environment filtering is not a filesystem sandbox. npm can still read files available to the
  hahobot process, including the home-directory `.npmrc` and ClawHub config; those files are trusted
  operator inputs. Use a container or VM when executing third-party packages under a stronger
  isolation requirement.

**Exec process cleanup:**
- Timeout and cancellation terminate the command's owned process tree (a POSIX process group or a
  Windows Job Object when available), not only the shell parent. This is lifecycle cleanup, not a
  security sandbox; use bubblewrap, a container, or a VM for isolation.

**WhatsApp Bridge:**
- The bridge binds to `127.0.0.1:3001` (localhost only, not accessible from external network)
- Set `bridgeToken` to authenticate Python and Node.js using a constant-time token comparison.
- Group authorization uses the individual participant identified by the patched Baileys client.
  The Python channel checks access before transcribing downloaded audio. Deploy the locked bridge
  version when upgrading. [Baileys security advisory](https://github.com/WhiskeySockets/Baileys/security/advisories/GHSA-qvv5-jq5g-4cgg)
- Keep authentication data in `~/.hahobot/whatsapp-auth` secure (mode 0700)

### 6. Dependency Security

**Critical**: Keep dependencies updated!

```bash
# Check for vulnerable dependencies
pip install pip-audit
pip-audit

# Update to latest secure versions
pip install --upgrade hahobot-ai
```

For Node.js dependencies (WhatsApp bridge):
```bash
cd bridge
npm audit
npm audit fix
```

**Important Notes:**
- Keep the configured provider SDKs and HTTP clients up to date with security fixes
- We've updated `ws` to `>=8.17.1` to fix DoS vulnerability
- Run `pip-audit` or `npm audit` regularly
- Subscribe to security advisories for hahobot and its dependencies

### 7. Production Deployment

For production use:

1. **Isolate the Environment**
   ```bash
   # Run in a container or VM
   docker run --rm -it -v "$PWD":/app -w /app python:3.11
   pip install -e .
   ```

2. **Use a Dedicated User**
   ```bash
   sudo useradd -m -s /bin/bash hahobot
   sudo -u hahobot hahobot gateway
   ```

3. **Set Proper Permissions**
   ```bash
   chmod 700 ~/.hahobot
   chmod 600 ~/.hahobot/config.json
   chmod 700 ~/.hahobot/whatsapp-auth
   ```

4. **Enable Logging**
   ```bash
   # Configure log monitoring
   tail -f ~/.hahobot/logs/hahobot.log
   ```

5. **Use Rate Limiting**
   - Configure rate limits on your API providers
   - Monitor usage for anomalies
   - Set spending limits on LLM APIs

6. **Regular Updates**
   ```bash
   # After syncing your local checkout, reinstall it
   pip install -e .
   ```

### 8. Development vs Production

**Development:**
- Use separate API keys
- Test with non-sensitive data
- Enable verbose logging
- Use a test Telegram bot

**Production:**
- Use dedicated API keys with spending limits
- Restrict file system access
- Enable audit logging
- Regular security reviews
- Monitor for unusual activity

### 9. Data Privacy

- **Logs may contain sensitive information** - secure log files appropriately
- **LLM providers see your prompts** - review their privacy policies
- **Chat history is stored locally** - protect the `~/.hahobot` directory
- **API keys are in plain text** - use OS keyring for production

### 10. Incident Response

If you suspect a security breach:

1. **Immediately revoke compromised API keys**
2. **Review logs for unauthorized access**
   ```bash
   grep "Access denied" ~/.hahobot/logs/hahobot.log
   ```
3. **Check for unexpected file modifications**
4. **Rotate all credentials**
5. **Update to latest version**
6. **Report the incident** to maintainers

## Security Features

### Built-in Security Controls

✅ **Input Validation**
- Path traversal protection on file operations
- Dangerous command pattern detection
- Input length limits on HTTP requests

✅ **Authentication**
- Allow-list based access control — in `v0.1.4.post3` and earlier empty `allowFrom` allowed all; since `v0.1.4.post4` it denies all (`["*"]` explicitly allows all)
- Failed authentication attempt logging

✅ **Resource Protection**
- Command execution timeouts (60s default)
- Output truncation (10KB limit)
- HTTP request timeouts (10-30s)

✅ **Secure Communication**
- HTTPS for all external API calls
- TLS for Telegram API
- WhatsApp bridge: localhost-only binding + optional token auth

## Known Limitations

⚠️ **Current Security Limitations:**

1. **No Rate Limiting** - Users can send unlimited messages (add your own if needed)
2. **Plain Text Config** - API keys stored in plain text (use keyring for production)
3. **No Session Management** - No automatic session expiry
4. **Limited Command Filtering** - Only blocks obvious dangerous patterns (enable the bwrap sandbox for kernel-level isolation on Linux)
5. **No Audit Trail** - Limited security event logging (enhance as needed)

## Security Checklist

Before deploying hahobot:

- [ ] API keys stored securely (not in code)
- [ ] Config file permissions set to 0600
- [ ] `allowFrom` lists configured for all channels
- [ ] Running as non-root user
- [ ] Exec sandbox enabled (`"tools.exec.sandbox": "bwrap"`) on Linux deployments
- [ ] File system permissions properly restricted
- [ ] Dependencies updated to latest secure versions
- [ ] Logs monitored for security events
- [ ] Rate limits configured on API providers
- [ ] Backup and disaster recovery plan in place
- [ ] Security review of custom skills/tools

## Updates

**Last Updated**: 2026-11-30

For the latest security updates and announcements, check:
- [Hahobot security advisories](https://github.com/HuaGCS/Hahobot/security/advisories)
- [Hahobot releases](https://github.com/HuaGCS/Hahobot/releases)

## License

See LICENSE file for details.
