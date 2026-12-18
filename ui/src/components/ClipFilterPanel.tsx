/* Shared status, source, ratio, and tag filters for the Inbox and Library. */

import React from "react";
import {
  type FilterKey,
  type FilterState,
  type RatioFilter,
  type SourceFilter,
  type StatusFilter,
} from "../lib/clipFilters";

interface ClipFilterPanelProps {
  filters: FilterState;
  onChange: <K extends FilterKey>(key: K, value: FilterState[K]) => void;
}

export default function ClipFilterPanel({
  filters,
  onChange,
}: ClipFilterPanelProps) {
  return (
    <section className="card">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <div>
          <label
            htmlFor="clip-filter-status"
            className="small muted mb-1 block"
          >
            Status
          </label>
          <select
            id="clip-filter-status"
            value={filters.status}
            onChange={(e: React.ChangeEvent<HTMLSelectElement>) =>
              onChange("status", e.target.value as StatusFilter)
            }
            className="input"
          >
            <option value="all">All</option>
            <option value="draft">Draft</option>
            <option value="ready">Ready</option>
            <option value="scheduled">Scheduled</option>
            <option value="published">Published</option>
          </select>
        </div>
        <div>
          <label
            htmlFor="clip-filter-source"
            className="small muted mb-1 block"
          >
            Source
          </label>
          <select
            id="clip-filter-source"
            value={filters.source}
            onChange={(e: React.ChangeEvent<HTMLSelectElement>) =>
              onChange("source", e.target.value as SourceFilter)
            }
            className="input"
          >
            <option value="all">All</option>
            <option value="youtube">YouTube</option>
            <option value="twitch">Twitch</option>
            <option value="kick">Kick</option>
            <option value="tiktok">TikTok</option>
            <option value="instagram">Instagram</option>
            <option value="facebook">Facebook</option>
            <option value="x">X</option>
            <option value="rumble">Rumble</option>
            <option value="vimeo">Vimeo</option>
          </select>
        </div>
        <div>
          <label htmlFor="clip-filter-ratio" className="small muted mb-1 block">
            Ratio
          </label>
          <select
            id="clip-filter-ratio"
            value={filters.ratio}
            onChange={(e: React.ChangeEvent<HTMLSelectElement>) =>
              onChange("ratio", e.target.value as RatioFilter)
            }
            className="input"
          >
            <option value="all">All</option>
            <option value="9:16">9:16</option>
            <option value="1:1">1:1</option>
          </select>
        </div>
        <div>
          <label htmlFor="clip-filter-tag" className="small muted mb-1 block">
            Tags
          </label>
          <select
            id="clip-filter-tag"
            value={filters.tag}
            onChange={(e: React.ChangeEvent<HTMLSelectElement>) =>
              onChange("tag", e.target.value as string)
            }
            className="input"
          >
            <option value="all">All</option>
            <option value="viral">Viral</option>
            <option value="energy">Energy</option>
            <option value="funny">Funny</option>
            <option value="tutorial">Tutorial</option>
            <option value="highlight">Highlight</option>
            <option value="trending">Trending</option>
          </select>
        </div>
      </div>
    </section>
  );
}
