/* Define browser routes for ClipGrid.

Load pages on demand and group workspace routes under the shared layout and
error boundaries.
 */

import { lazy } from "react";
import {
  createBrowserRouter,
  createRoutesFromElements,
  Navigate,
  Outlet,
  Route,
  RouterProvider,
  useLocation,
} from "react-router-dom";
import Layout from "./components/Layout";
import PageBoundary from "./components/PageBoundary";

const Dashboard = lazy(() => import("./pages/Dashboard"));
const Inbox = lazy(() => import("./pages/Inbox"));
const LiveConsole = lazy(() => import("./pages/LiveConsole"));
const Studio = lazy(() => import("./pages/Studio"));
const Library = lazy(() => import("./pages/Library"));
const Scheduler = lazy(() => import("./pages/Scheduler"));
const Settings = lazy(() => import("./pages/Settings"));
const Admin = lazy(() => import("./pages/admin"));
const NotFound = lazy(() => import("./pages/NotFound"));
const Landing = lazy(() => import("./pages/Landing"));
const Login = lazy(() => import("./pages/Login"));
const Signup = lazy(() => import("./pages/Signup"));
const Reset = lazy(() => import("./pages/Reset"));
const Legal = lazy(() => import("./pages/Legal"));
const Logout = lazy(() => import("./pages/Logout"));
const Discover = lazy(() => import("./pages/Discover"));
const Campaigns = lazy(() => import("./pages/Campaigns"));
const Creators = lazy(() => import("./pages/Creators"));

function PageRedirect({
  to,
  hash,
  tab,
}: {
  to: string;
  hash?: string;
  tab?: string;
}) {
  const location = useLocation();
  let search = location.search;
  if (tab) {
    const params = new URLSearchParams(search);
    params.set("tab", tab);
    search = params.toString();
  }
  return (
    <Navigate
      to={{
        pathname: to,
        search,
        hash: hash ?? location.hash,
      }}
      replace
    />
  );
}

function RouteBoundary() {
  const location = useLocation();
  return (
    <PageBoundary resetKey={location.pathname}>
      <Outlet />
    </PageBoundary>
  );
}

const router = createBrowserRouter(
  createRoutesFromElements(
    <Route element={<RouteBoundary />}>
      <Route path="/" element={<Landing />} />
      <Route path="/login" element={<Login />} />
      <Route path="/signup" element={<Signup />} />
      <Route path="/reset" element={<Reset />} />
      <Route path="/privacy" element={<Legal page="privacy" />} />
      <Route path="/terms" element={<Legal page="terms" />} />
      <Route path="/acceptable-use" element={<Legal page="acceptable-use" />} />
      <Route path="/cookie" element={<Legal page="cookie" />} />
      <Route path="/dmca" element={<Legal page="dmca" />} />
      <Route path="/data-deletion" element={<Legal page="data-deletion" />} />
      <Route path="/logout" element={<Logout />} />
      <Route path="/admin" element={<Admin />} />
      <Route path="/app" element={<Layout />}>
        <Route index element={<Dashboard />} />
        <Route path="dashboard" element={<PageRedirect to="/app" />} />
        <Route path="jobs/new" element={<Dashboard />} />
        <Route path="inbox" element={<Inbox />} />
        <Route path="live" element={<PageRedirect to="/app/live-console" />} />
        <Route path="live-console" element={<LiveConsole />} />
        <Route path="discover" element={<Discover />} />
        <Route path="campaigns" element={<Campaigns />} />
        <Route path="studio" element={<Studio />} />
        <Route
          path="styles"
          element={<PageRedirect to="/app/studio" tab="styles" />}
        />
        <Route path="library" element={<Library />} />
        <Route path="creators" element={<Creators />} />
        <Route path="autopilot" element={<Scheduler />} />
        <Route path="scheduler" element={<Scheduler />} />
        <Route path="settings" element={<Settings />} />
        <Route
          path="settings/apps"
          element={<PageRedirect to="/app/settings" hash="#apps-title" />}
        />
        <Route path="*" element={<NotFound />} />
      </Route>
      <Route path="*" element={<NotFound />} />
    </Route>,
  ),
);

export default function App() {
  return <RouterProvider router={router} />;
}
