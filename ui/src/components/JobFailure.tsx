import { Link } from "react-router-dom";

export interface FailedJob {
  id: string;
  title?: string;
  error?: string;
}

export function JobFailure({ job }: { job: FailedJob }) {
  return (
    <div className="notice error" role="alert">
      <div>
        <strong>{job.title || `Job ${job.id}`} stopped</strong>
        <p>{/unable to download video data: HTTP Error 403/i.test(job.error || "")
          ? "The video host refused the download (403). Try a fresh link or upload the original video."
          : job.error || "The video could not be processed."}</p>
        {/model|language/i.test(job.error || "") && (
          <p>Ask your administrator to install the missing speech model or choose an available language.</p>
        )}
        <Link className="btn-secondary" to="/app">Try another upload or link</Link>
      </div>
    </div>
  );
}
