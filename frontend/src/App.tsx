import { BrowserRouter, Routes, Route, Link, useLocation } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import HomePage from './pages/HomePage';
import UploadPage from './pages/UploadPage';
import ReviewPage from './pages/ReviewPage';
import PromptsPage from './pages/PromptsPage';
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

// Cycle 1 Finding #8 — `key={location.pathname}` forces the ErrorBoundary to
// remount when the user navigates, which clears the captured error. Without
// this, hitting a render error on `/review/5` and then typing `/` in the URL
// bar leaves the user stuck on the fallback because the boundary's state is
// still set. The outer ErrorBoundary in main.tsx remains as a last-resort
// safety net for errors thrown above the router (e.g., during provider setup).
function RouteAwareBoundary({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  return <ErrorBoundary key={location.pathname}>{children}</ErrorBoundary>;
}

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
          <NavLink to="/prompts">Prompts</NavLink>
        </div>
      </nav>
      <main className="main-content">
        <RouteAwareBoundary>
          <Routes>
            <Route path="/" element={<HomePage />} />
            <Route path="/upload" element={<UploadPage />} />
            <Route path="/review/:sessionId" element={<ReviewPage />} />
            <Route path="/prompts" element={<PromptsPage />} />
          </Routes>
        </RouteAwareBoundary>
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
