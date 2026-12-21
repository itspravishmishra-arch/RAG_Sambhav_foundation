# DataLens

Extract frontend/ alongside server.py. Nothing in the backend needs editing.

## Try offline

Open DataLens-demo.html in Chrome or Edge. Click one of the three questions to replay results from the Projects evaluation. The demo only supports the three listed questions. Its query examples illustrate the counts. No network connection or sign-in is needed.

## Live local app

Use Node.js 22.12 or later and the Python environment already set up for the project. From the backend directory with your existing environment variables and server dependencies installed, run

    python -m uvicorn server:create_app --factory --host 127.0.0.1 --port 8000

In another terminal in the same project directory run

    cd frontend
    npm ci
    npm run dev

Open the local URL printed by Vite. For a different backend address copy .env.example to .env.local in frontend and change API_TARGET. Restart Vite. Keep database credentials and model keys in the backend only. For JWT mode use Settings to supply an existing API bearer token. Connecting resets this tab's workspace. Use only on a trusted local machine. For deployment, serve dist/ behind HTTPS with a same-origin reverse proxy for /v1 and integrate your identity provider.

## Interaction

Enter sends, Shift+Enter adds a line. Database selection starts a fresh session. Auto-select lets the backend route. Selecting a clarification option resubmits the question with that source. Stop waiting cancels the browser request only. Animated messages indicate waiting, not real pipeline stages. The clock opens history. Bookmark a question to reuse it. Reloading removes the tab's history, saved questions and token. History retains up to 40 chats. Data explorer lists authorised databases only.

Single numeric results get a KPI. Two-column category and nonnegative numeric results with 2–12 rows get bars and a table toggle. Other rows display as tables. CSV exports returned rows. The demo ring combines two reference counts. Live counts do not imply a denominator. View query shows the API's sql field, including MongoDB JSON.

## Development

npm run build checks TypeScript and builds dist/. npm run preview serves the live build locally. npm run demo starts the sample app. npm run demo-file regenerates the portable HTML. React state, CSS and Lucide icons keep the UI lightweight. src/api.ts handles the server and demonstration cases, src/main.tsx handles interactions and src/Result.tsx handles presentation and export. The display name is a cosmetic placeholder in main.tsx.
