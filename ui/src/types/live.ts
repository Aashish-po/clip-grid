export interface LiveStream {
  id: string;
  title: string;
  creator_name: string;
  platform: "youtube" | "twitch" | "kick" | "custom";
  source_url: string;
  hls_url: string;
  thumbnail_url?: string;
  viewer_count?: number;
  status: "live" | "starting" | "offline";
  started_at?: string;
}
