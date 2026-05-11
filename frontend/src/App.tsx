import { BrowserRouter, Routes, Route, Link, useLocation } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import HomePage from './pages/HomePage';
import UploadPage from './pages/UploadPage';
import ReviewPage from './pages/ReviewPage';
import PromptsPage from './pages/PromptsPage';
import LibraryPage from './pages/LibraryPage';
import AskLibraryPage from './pages/AskLibraryPage';
import { ErrorBoundary } from './components/ErrorBoundary';
import './App.css';

const queryClient = new QueryClient();

function NavLink({ to, children }: { to: string; children: React.ReactNode }) {
  const location = useLocation();
  const isActive = location.pathname === to;
  return (
    <Link to={to} className={`nav-link ${isActive ? 'active' : ''}`}>
      {children}
    </Link>
  );
}

// Cycle 2 Finding #1 — per-route ErrorBoundary placement. The previous
// `RouteAwareBoundary` wrapper used `key={location.pathname}` around <Routes>,
// which unmounted the entire route tree on every URL change — including
// same-route param changes (`/review/1` → `/review/2`), which used to keep
// <ReviewPage> mounted with new params. Per-route boundaries restore that
// behavior: same route → same element instance → React reconciles props;
// different route → React Router unmounts the old element (and its boundary)
// naturally. The outer ErrorBoundary in main.tsx is the last-resort safety
// net for errors thrown above the router.
function Layout() {
  return (
    <div className="app-container">
      <nav className="navbar">
        <Link to="/" className="nav-brand">
          <h1>Flashcard Generator</h1>
        </Link>
        <div className="nav-links">
          <NavLink to="/">Sessions</NavLink>
          <NavLink to="/upload">Upload</NavLink>
          <NavLink to="/library">Library</NavLink>
          <NavLink to="/ask">Ask</NavLink>
          <NavLink to="/prompts">Prompts</NavLink>
        </div>
      </nav>
      <main className="main-content">
        <Routes>
          <Route
            path="/"
            element={<ErrorBoundary><HomePage /></ErrorBoundary>}
          />
          <Route
            path="/upload"
            element={<ErrorBoundary><UploadPage /></ErrorBoundary>}
          />
          <Route
            path="/review/:sessionId"
            element={<ErrorBoundary><ReviewPage /></ErrorBoundary>}
          />
          <Route
            path="/prompts"
            element={<ErrorBoundary><PromptsPage /></ErrorBoundary>}
          />
          <Route
            path="/library"
            element={<ErrorBoundary><LibraryPage /></ErrorBoundary>}
          />
          <Route
            path="/ask"
            element={<ErrorBoundary><AskLibraryPage /></ErrorBoundary>}
          />
        </Routes>
      </main>
    </div>
  );
}

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Layout />
      </BrowserRouter>
    </QueryClientProvider>
  );
}

export default App;
