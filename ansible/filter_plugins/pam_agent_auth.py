# A sudo PAM file with sudo by SSH key (tasks/sudo_by_key.yml).
#
#   content | pam_agent_auth(lines)   -> the file with exactly `lines`, in order,
#                                        directly above its first
#                                        "@include common-auth", and no other
#                                        pam_ssh_agent_auth line
#
# The same rules host-config's pam_render and pam_apply follow on the Proxmox
# hosts (ADR-0015, decision 7). PAM has no validator, so this is the check:
#   - only the two lines corliss-ops writes are recognised. Any other
#     uncommented pam_ssh_agent_auth line was written by someone else, and is
#     never guessed about: it fails, and nothing is changed.
#   - a file with no "@include common-auth" fails.
#   - the result must differ from the input in pam_ssh_agent_auth lines only,
#     and the wanted lines must sit directly above common-auth. Asserted after
#     rendering, so a bug here fails rather than writes.
# Whitespace inside a line is compared normalised, as host-config does, so a
# hand-typed line with tabs is recognised and rewritten in canonical form.

import re

from ansible.errors import AnsibleFilterError

KNOWN = (
    "auth sufficient pam_ssh_agent_auth.so file=/etc/security/sudo_keys.d/%u",
    "auth sufficient pam_ssh_agent_auth.so file=/etc/security/sudo_keys",
)
COMMON_AUTH = re.compile(r"^\s*@include\s+common-auth\s*$")


def _norm(line):
    return " ".join(line.split())


def _is_agent_line(line):
    return not line.lstrip().startswith("#") and "pam_ssh_agent_auth" in line


def pam_agent_auth(content, lines):
    lines = [_norm(x) for x in lines]
    for line in lines:
        if line not in KNOWN:
            raise AnsibleFilterError("pam_agent_auth: not a line corliss-ops writes: %s" % line)
    old = content.splitlines()
    new, done = [], False
    for line in old:
        if _is_agent_line(line):
            if _norm(line) in KNOWN:
                continue
            raise AnsibleFilterError(
                "a pam_ssh_agent_auth line corliss-ops did not write: %r. "
                "Fix it by hand; nothing was changed" % line)
        if not done and COMMON_AUTH.match(line):
            new.extend(lines)
            done = True
        new.append(line)
    if not done:
        raise AnsibleFilterError("no '@include common-auth' line; not touching this file")

    # The self-check: nothing but pam_ssh_agent_auth lines differ, and the
    # wanted lines sit directly above common-auth.
    if [x for x in old if not _is_agent_line(x)] != [x for x in new if not _is_agent_line(x)]:
        raise AnsibleFilterError("pam_agent_auth: the edit would change more than its pam_ssh_agent_auth lines")
    i = next(n for n, x in enumerate(new) if COMMON_AUTH.match(x))
    if new[i - len(lines):i] != lines:
        raise AnsibleFilterError("pam_agent_auth: the lines would not sit directly above @include common-auth")

    return "\n".join(new) + "\n"


class FilterModule(object):
    def filters(self):
        return {"pam_agent_auth": pam_agent_auth}
