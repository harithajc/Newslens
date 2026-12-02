"""Generate a safe sample comic using only the local PanelPulse scene pack."""
from pathlib import Path

if __package__:
    from .comic_v3 import (
        generate_comic_script_v3,
        render_comic_v3,
        select_scene_paths_v3,
    )
else:
    from comic_v3 import (
        generate_comic_script_v3,
        render_comic_v3,
        select_scene_paths_v3,
    )


def main() -> Path:
    title = "New battery design could make electric cars charge faster"
    summary = (
        "Researchers developed a battery design that may reduce charging time. "
        "The team says tests will continue this year."
    )
    content = (
        "The prototype reached an 80 percent charge in 12 minutes during a lab test. "
        "More testing is needed before the technology is ready for drivers."
    )

    script = generate_comic_script_v3(title, summary, content)
    malformed = generate_comic_script_v3(
        title,
        summary,
        content,
        script_provider=lambda *_args: '{"panels":',
    )
    failed = generate_comic_script_v3(
        title,
        summary,
        content,
        script_provider=lambda *_args: (_ for _ in ()).throw(RuntimeError("provider unavailable")),
    )
    assert malformed == script
    assert failed == script
    assert len(script["panels"]) == 4
    for index, panel in enumerate(script["panels"]):
        assert len(panel["bubble_text"].split()) <= 10
        assert panel["mood"] == ("hook", "reveal", "context", "closing")[index]
        if "bottom_caption" in panel:
            assert len(panel["bottom_caption"].split()) <= 5
            assert panel["bottom_caption"] == panel["bottom_caption"].upper()

    scenes = select_scene_paths_v3(title, summary, content, script)
    assert len(scenes) == 4
    assert len(set(scenes)) == 4
    assert all(scene.is_file() for scene in scenes)

    output_path = Path(__file__).resolve().parent / "test_v3_output.png"
    render_comic_v3(script, scenes, output_path)
    print(f"Saved sample comic: {output_path}")
    return output_path


if __name__ == "__main__":
    main()
