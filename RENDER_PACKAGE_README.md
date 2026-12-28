# GST 80:20 Render Package

This is the lean production source package. Copy its contents to the root of a private Git repository and deploy it as a Render Blueprint using `render.yaml`.

Start with:

1. `CLIENT_DEPLOYMENT_CHECKLIST.md` for client deployment and credentials.
2. `RENDER_DEPLOYMENT.md` for deployment detail.
3. `USER_GUIDE.md` for the end-user workflow.

The package intentionally excludes local databases, uploads, backups, tests, demo workbooks, Windows installers, build artefacts and development caches. The application image contains the canonical in-product guide at `app/knowledge/user_guide.md` so the help centre and chatbot can use it at runtime.
