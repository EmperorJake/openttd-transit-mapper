"""In-memory counterpart to the local /api/import and /api/render endpoints."""
import json
from metro_editor import load_project

# Keep the current project and its predecessor if an import is cancelled.
projects = {}


def request(action, manifest, save):
    data = json.loads(manifest)
    if action == "import":
        project = load_project(data, save.to_bytes())
        key = str(id(project))
        projects[key] = project
        if len(projects) > 2:
            del projects[next(iter(projects))]
        return json.dumps(dict(project=key, **project.describe())).encode()
    return projects[data["project"]].render(data, data["format"])
