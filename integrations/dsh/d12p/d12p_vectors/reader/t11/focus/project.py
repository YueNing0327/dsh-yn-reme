"""Project only generated session tags, never strip user-supplied context."""
import re
def project(text):
    return re.sub(r'^(\[user(?: @ [^\]]+)?\] )\[会话[A-F0-9]{8}\] ',r'\1',text,count=1)
