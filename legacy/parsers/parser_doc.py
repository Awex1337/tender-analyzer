import shutil
import subprocess


def parse_doc(file_path: str) -> str:
    """
    Parse a .doc file using antiword.

    Args:
        file_path: Path to the .doc file.

    Returns:
        Extracted text content.

    Raises:
        RuntimeError: If antiword is not installed.
        ValueError: If the file cannot be parsed (e.g., not a valid .doc file).
    """
    which_result = shutil.which("antiword")
    if which_result is None:
        raise RuntimeError(
            "antiword not found. Install it with: sudo apt install antiword"
        )

    try:
        result = subprocess.run(
            [which_result, file_path],
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout
    except subprocess.CalledProcessError as e:
        raise ValueError(
            f"Failed to parse .doc file: {e.stderr.strip() if e.stderr else str(e)}"
        ) from e


if __name__ == "__main__":
    # Demonstrate RuntimeError when antiword is not installed
    try:
        text = parse_doc("test.doc")
        print(text)
    except RuntimeError as e:
        print(f"Error: {e}")
    except FileNotFoundError as e:
        print(f"Error: File not found - {e}")
