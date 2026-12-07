# AI Cover Letter Generator

## Overview

This application generates tailored cover letters based on job descriptions. It extracts relevant information from a user's resume and refines it according to the job posting.

## Features

- Extracts text from PDF resumes
- Parses job descriptions from URLs or user input
- Generates optimized cover letters based on past examples
- Supports iterative feedback for refinement

## Installation

1. Clone the repository:
   ```sh
   git clone https://github.com/yourusername/cover-letter-generator.git
   cd cover-letter-generator
   ```
2. Install dependencies:
   ```sh
   pip install -r requirements.txt
   ```

## Usage

There are two ways to use this application:

### 1. As a Flask Web App

Run the following command to start the web interface:

```sh
python app.py
```

Then, navigate to `http://127.0.0.1:5000/` in your web browser to use the application.

### 2. As a Command-Line Utility

Run the following command:

```sh
python generator.py
```

#### Example Usage

```
Job URL/description: https://www.linkedin.com/jobs/view/4076660630

**Software Engineer Jobs**
...

Feedback:
```

The command-line tool will extract job descriptions from the provided URL or allow manual input. It then generates a cover letter draft, which the user can refine with iterative feedback before saving the final version.

## Ollama Settings

The first run creates `ollama.json` with these defaults:

```json
{
    "model": "llama3.1",
    "context_length": 8192,
    "keep_alive": "30m"
}
```

- `model`: the Ollama model that writes the letters. Pull it first with `ollama pull <model>`. Keep Ollama up to date, since newer models need a newer Ollama.
- `context_length`: how much text (in tokens) the model can see at once, prompt and reply together. Ollama's own default is small and silently cuts off anything longer. 8192 fits an 8B model on an 8 GB GPU.
- `keep_alive`: how long Ollama keeps the model loaded after a request, so the next letter doesn't wait for it to load again.

Restart the app after changing `ollama.json`.

### Getting More Out of an 8 GB GPU

These two Ollama settings roughly halve the memory the context uses, which leaves room for a longer one (for example `"context_length": 16384` with an 8B model):

```
OLLAMA_FLASH_ATTENTION=1
OLLAMA_KV_CACHE_TYPE=q8_0
```

On Windows, add them as user environment variables, then quit Ollama from the tray icon and open it again.

To check that the model fits, run `ollama ps` while a letter is being written. The `PROCESSOR` column should say `100% GPU`; if part of the model is on the CPU, it will be much slower, so lower `context_length` or use a smaller model.

## File Structure

```
.
├── app.py            # Flask web application
├── generator.py      # Command-line cover letter generator
├── templates/        # HTML templates for web interface
├── static/           # CSS, JavaScript, and assets
├── requirements.txt  # Project dependencies
├── README.md         # Project documentation
```

## Technologies Used

- Python
- BeautifulSoup (for parsing job posting sites)
- Ollama (for cover letter generation)
- Flask (for web interface)
- PDFPlumber (for parsing resumes from PDFs)
- Playwright (for fetching job postings from URLs)


## Contributing

Contributions are welcome! Please submit a pull request or open an issue if you have suggestions.

## License

This project is licensed under the MIT-0 License.
