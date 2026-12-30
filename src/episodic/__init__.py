"""File-based graph creation and Markdown node ingestion."""

__version__ = "0.1.0"

from episodic.epgraph import EpisodeInfo, load_epgraph, save_epgraph

__all__ = ["EpisodeInfo", "load_epgraph", "save_epgraph"]
