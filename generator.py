import os
import re
import json
from datetime import datetime

import ollama as o
import pdfplumber
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright


# Settings for talking to Ollama, kept in `ollama.json` like the app's other config files.
#  -> The file is created with these defaults on first run; edit it to change them.
#  -> "model": the Ollama model that writes the letters. Pull it first with `ollama pull <name>`.
#  -> "context_length": how much text (in tokens) the model can see at once, prompt and reply together.
#     Ollama's own default is small and it silently cuts off anything longer, which used to drop
#     the resume or the instructions. 8192 fits an 8B model on an 8 GB GPU; see the README to go higher.
#  -> "keep_alive": how long Ollama keeps the model in GPU memory after a request.
#     Loading it can take 10-15 seconds, so keeping it around makes the next letter start right away.
ollama_options = {"model": "llama3.1", "context_length": 8192, "keep_alive": "30m"}
ollama_options_path = "ollama.json"
if not os.path.exists(ollama_options_path):
	with open(ollama_options_path, "w", encoding="utf-8") as ollama_options_file:
		json.dump(ollama_options, ollama_options_file, indent=4)
else:
	with open(ollama_options_path, "r", encoding="utf-8") as ollama_options_file:
		for key, value in json.load(ollama_options_file).items():
			ollama_options[key] = value

BASE_MODEL = ollama_options["model"]
CONTEXT_LENGTH = ollama_options["context_length"]
KEEP_ALIVE = ollama_options["keep_alive"]

# How many past letters to show the model as examples of the candidate's writing style.
#  -> Each one takes up room in the context, so only the most recent few are sent.
#  -> Three is enough to pick up a writing voice while leaving space for the resume and job posting.
MAX_EXAMPLES = 3

model = 'cover-letter-generator'
prompt = open("prompt.md", encoding="utf-8").read()

o.create(model=model, from_=BASE_MODEL, system=prompt)
ollama = o.Client()


def chat(model_name, messages, schema=None) -> str:

	# Sends a conversation to Ollama and returns the reply text. Every request goes through here.
	#  -> All requests must ask for the same context length: Ollama reloads the model from scratch
	#     whenever it changes, and this app switches between two model names on the same weights.
	#  -> `schema` asks Ollama to reply in JSON with exactly those fields, so replies can be read
	#     reliably instead of guessing from free text (for example, checking if it starts with "No").
	return ollama.chat(
		model_name,
		messages=messages,
		format=schema,
		options={"num_ctx": CONTEXT_LENGTH},
		keep_alive=KEEP_ALIVE,
	).message.content


def main():

	DATA_PATH = os.path.join("database", "local")
	RESUME_PATH = os.path.join(DATA_PATH, "resume.md")
	JOB_PATH = os.path.join(DATA_PATH, "job.md")
	LETTER_PATH = os.path.join(DATA_PATH, "letter.md")
	SAVE_PATH = os.path.join(DATA_PATH, "saved")
	os.makedirs(SAVE_PATH, exist_ok=True)

	try:
		if not os.path.exists(RESUME_PATH):
			print("\033[90mStatus: Reading your resume...\033[90m")
			resume = parse_pdf("resume.pdf")
			open(RESUME_PATH, "w", encoding="utf-8").write(resume)
		else:
			resume = open(RESUME_PATH, encoding="utf-8").read()
	except Exception as e:
		raise Exception("Please save your resume with the filename `resume.pdf`.") from e

	job_posting = input("Job URL/description: ")
	if job_posting.startswith("http://") or job_posting.startswith("https://"):
		job_posting = get_job_posting(job_posting)
	else:
		i = True
		while True:
			try:
				if i:
					i = input("...")
				else:
					i = input("... (Press <CTRL+C>) ")
			except KeyboardInterrupt:
				print()
				break
			job_posting += f"\n{i}"
		print(f"\033[90mStatus: Formatting job posting...\033[90m")
		job_posting = text_to_markdown(job_posting)

	print("\033[34m")
	[print(line) for line in job_posting.splitlines()]
	print("\033[0m")

	open(JOB_PATH, "w", encoding="utf-8").write(job_posting)

	examples = []
	# Save folders are named by date and time, so sorting puts the newest letters last
	for directory in sorted(os.listdir(SAVE_PATH)):
		path = os.path.join(SAVE_PATH, directory)
		if os.path.isdir(path):
			# print(f"Loading `{path}`...")
			examples += [load(path)]
	# print(examples)

	feedback = []
	while True:
		cover_letter, title = generate(examples=examples, resume=resume, job_posting=job_posting, comments=feedback)
		open(LETTER_PATH, "w", encoding="utf-8") \
			.write(cover_letter)
		print("\033[32m")
		[print(line) for line in cover_letter.splitlines()]
		print("\033[0m")
		try:
			f = input("Feedback: ")
		except KeyboardInterrupt:
			break
		if f:
			feedback += [f]

	if input("\nSave? (y/n): ").lower() == "y":
		path = save(SAVE_PATH, resume, job_posting, cover_letter, title=title)
		print(f"Saved to `{path}`.")


# The shape of the first draft's reply: the job's title and the letter itself.
#  -> Asking for both at once saves a separate request just to name the job.
DRAFT_SCHEMA = {
	"type": "object",
	"properties": {
		"title": {"type": "string"},
		"letter": {"type": "string"}
	},
	"required": ["title", "letter"]
}


def generate(examples=[], resume="", job_posting="", comments=[], sample="", callback=lambda message: print(f"\033[90mStatus: {message}\033[90m"), debug=False, log_path="messages.md"):
	
	messages = []

	# Only the letters from past saves are shown to the model, as examples of how the candidate writes.
	#  -> Each save also holds a resume and job posting, but the resume is almost always the same one
	#     sent below, and repeating it for every example filled up the model's context.
	#  -> Saves are passed in oldest first, so this keeps the most recent letters.
	example_letters = [letter for _, _, letter in examples][-MAX_EXAMPLES:]

	def format_user_message(resume, job_posting, comments=[]):
		
		lines = [
			"Read this candidate's resume:",
			"```",
			resume,
			"```",
			"",
			"And read this job posting:",
			"```",
			job_posting,
			"```"
		]

		if example_letters:
			lines += [
				"",
				"Here are cover letters the candidate wrote for other jobs. Match their voice and style, but only mention details that fit this job posting:"
			]
			for example_letter in example_letters:
				lines += [
					"```",
					example_letter,
					"```"
				]
	
		if not sample: # or len(comments) > 0:
			lines += [
				"",
				"Now write the candidate's cover letter based on their resume and the job posting.",
			]
		else:
			lines += [
				"",
				"Now revise the candidate's last cover letter to fit the new job posting:",
				"```",
				sample,
				"```"
			]

		if len(comments) > 0:

			lines += [
				"", 
				"The candidate also stated the following:",
				# "```"
			]

			lines += [f"*   {comment.strip()}" for comment in comments]

		lines += [
			"",
			"Reply in JSON with two fields:",
			"*   \"title\": the job title and company name, formatted as `<job title> at <company name>`.",
			"*   \"letter\": the complete cover letter, with a blank line between paragraphs."
		]

		# print(*lines)

		return "\n".join(lines)

	messages += [
		{
			"role": "user",
			"content": format_user_message(resume, job_posting, comments)
		}
	]

	# print([message["content"] for message in messages])

	# if len(comments) < 1:
	callback("Writing draft 1...")
	# else:
		# callback("Reviewing your feedback...")

	reply = chat(model, messages, schema=DRAFT_SCHEMA)

	# Reads the title and letter out of the JSON reply.
	#  -> If the reply isn't JSON (an Ollama too old to support JSON replies), the whole reply
	#     is used as the letter and the title is asked for separately, like before.
	try:
		draft = json.loads(reply)
	except json.JSONDecodeError:
		draft = {"title": "", "letter": reply}
	title = draft.get("title", "").strip().split("\n")[0] or pick_job_title(job_posting)
	cover_letter = draft.get("letter", "") \
		.strip() \
		.replace("\n\n", "\n") \
		.replace("\n", "\n\n")

	# Kept in the conversation as plain text rather than the JSON reply.
	#  -> The rewrite requests that follow ask for plain text, and the model tends to copy
	#     the format of its own earlier replies.
	messages += [
		{
			"role": "assistant",
			"content": cover_letter
		}
	]

	clear_message_logs(log_path=log_path, debug=debug)
	log_messages(messages[-2:], title="Generate", log_path=log_path, debug=debug)

	DONE_MESSAGE = "All Done!"
	for n in range(1, 3):
		callback(f"Reviewing draft {n}...")
		feedback = validate(letter=cover_letter, resume=resume, job=job_posting, debug=debug, log_path=log_path)
		if feedback:
			callback(f"Writing draft {n + 1}...")
			cover_letter = revise(messages=messages, letter=cover_letter, feedback=feedback, comments=comments, debug=debug, log_path=log_path)
		else:
			callback(DONE_MESSAGE)
			return cover_letter, title
	callback(DONE_MESSAGE)
	return cover_letter, title


# The shape of a review check's reply: a list of problems found in the letter.
#  -> One request per check is enough: an empty list means the letter passed, so there's
#     no need for a second request asking the model to sum up its answer as "Yes" or "No".
ISSUES_SCHEMA = {
	"type": "object",
	"properties": {
		"issues": {
			"type": "array",
			"items": {"type": "string"}
		}
	},
	"required": ["issues"]
}

ISSUES_INSTRUCTION = "Reply in JSON with one field, \"issues\": a list with one short sentence per problem. Only list clear problems; if there are none, reply with an empty list."


def validate(letter="", resume="", job="", debug=False, log_path=""): #TODO compare job description to cover letter

	def read_issues(reply) -> str:

		# Turns a check's JSON reply into a bulleted list for the rewrite request ("" if no problems).
		#  -> If the reply can't be read, the letter is treated as passing, so a bad reply
		#     never triggers a rewrite based on nothing.
		try:
			issues = json.loads(reply)["issues"]
		except (json.JSONDecodeError, KeyError, TypeError):
			return ""
		return "\n".join([f"*   {str(issue).strip()}" for issue in issues if str(issue).strip()])

	def compare_resume():

		# The rules after the question spell out what counts as a problem.
		#  -> Without them, small models list things that aren't exaggerations, like skills that
		#     are on the resume's skills list, what the letter says about the company, or doubts
		#     about whether the resume's own numbers are believable.
		#  -> Every listed problem triggers a rewrite, and rewrites tend to drop good specifics,
		#     so false alarms make letters both slower and blander.
		content = "\n".join([
			"Read this candidate's resume:",
			"```",
			resume,
			"```",
			"",
			"Now read the candidate's cover letter:",
			"```",
			letter,
			"```",
			"",
			"What qualifications did the candidate mention in the cover letter, but not their resume (if any)?",
			"",
			"I want to ensure that the candidate is not exaggerating their skills and/or experience.",
			"",
			"Only count skills, tools, jobs, employers, degrees and results (like numbers or achievements) that the candidate claims to have. Before listing one, look for it everywhere in the resume, including the skills list. If it's there in any wording, don't list it.",
			"",
			"Don't list what the letter says about the company or the job, the candidate's enthusiasm or opinions, or whether something on the resume seems believable.",
			"",
			ISSUES_INSTRUCTION
		])

		messages = [
			{
				"role": "user",
				"content": content
			}
		]

		reply = chat(model, messages, schema=ISSUES_SCHEMA)

		messages += [
			{
				"role": "assistant",
				"content": reply
			}
		]

		log_messages(messages, title="Compare Resume", log_path=log_path, debug=debug)

		return read_issues(reply)

	def compare_job():

		# The rules after the question narrow this check to its purpose: catching a letter
		# written for a different job (for example, details copied from an example letter).
		#  -> Without them, small models flag skills from the candidate's background that the
		#     job doesn't ask for, or naming one of several options the job allows (Flask or Django).
		content = "\n".join([
			"Read this job description:",
			"```",
			job,
			"```",
			"",
			"Now read this candidate's cover letter:",
			"```",
			letter,
			"```",
			"",
			"What job requirements or job title did the candidate reference in the cover letter that cannot be found in the job description (if any)?",
			"",
			"I want to ensure that the candidate's cover letter is properly tailored to this job, and not a different job.",
			"",
			"Only list mistakes that point to a different job: a different company name or job title, or requirements the letter says this job has that the job description doesn't mention.",
			"",
			"It's fine for the letter to mention skills or experience from the candidate's background that the job doesn't ask for, or to name one of several options the job description allows.",
			"",
			ISSUES_INSTRUCTION
		])

		messages = [
			{
				"role": "user",
				"content": content
			}
		]

		reply = chat(model, messages, schema=ISSUES_SCHEMA)

		messages += [
			{
				"role": "assistant",
				"content": reply
			}
		]

		log_messages(messages, title="Compare Job Description", log_path=log_path, debug=debug)

		return read_issues(reply)
	
	feedback = ""

	context = "\nYou should apply the following feedback in the revised cover letter:"

	resume_feedback = compare_resume()
	if resume_feedback:
		feedback += "\n".join([
			"",
			context,
			"```",
			resume_feedback,
			"```"
		])
		context = ""

	job_feedback = compare_job()
	if job_feedback:
		feedback += "\n".join([
			context,
			"```",
			job_feedback,
			"```"
		])
		context = ""

	return feedback
	

def revise(messages=[], letter="", feedback="", comments=[], debug=False, log_path=""):

	lines = [
		"Write a revised version of this cover letter:",
		"```",
		letter,
		"```",
		feedback
	]

	if len(comments) > 0:

		lines += [
			"", 
			"The candidate also stated the following:",
		]

		lines += [f"*   {comment.strip()}" for comment in comments]

	# Rewrites are told to leave everything else alone.
	#  -> Otherwise the model tends to reword the whole letter, and specific results from
	#     the resume (the strongest part of a cover letter) get lost along the way.
	lines += [
		"",
		"Only change what the feedback asks for. Keep the rest of the letter as it is, especially specific results and numbers from the resume.",
		"",
		"Reply ONLY with the cover letter, no commentary!"
	]

	messages += [{
		"role": "user",
		"content": "\n".join(lines)
	}]

	cover_letter = chat(model, messages)

	messages += [{
		"role": "assistant",
		"content": cover_letter
	}]

	log_messages(messages[-2:], title="Revise", log_path=log_path, debug=debug)

	return cover_letter \
		.strip() \
		.replace("\n\n", "\n") \
		.replace("\n", "\n\n")


def parse_pdf(filename: str) -> str:
	text = ""
	with pdfplumber.open(filename) as pdf:
		for page in pdf.pages:
			text += page.extract_text() + "\n"
	return text_to_markdown(text)


def get_html(url: str) -> str:
	with sync_playwright() as p:
		browser = p.chromium.launch(headless=True)
		page = browser.new_page()
		page.goto(url)
		content = page.content()
		browser.close()
		return content


def get_job_posting(url: str, callback=lambda message: print(f"\033[90mStatus: {message}\033[90m")):

	callback("Fetching job description...")

	html = get_html(url)
	text = parse_html(html)

	callback("Formatting job description...")

	messages = [
		{
			"role": "user",
			"content": "The following text was extracted from a job posting website.\n\n" \
				"```\n" \
				f"{text}\n" \
				"```\n\n" \
				"Please format all text relevant to the job posting into markdown, include all relevant information.\n\n"
				"Reply ONLY with the markdown, no commentary!"
		}
	]

	reply = chat(BASE_MODEL, messages) \
		.replace("\n", "\n\n")

	if "```" in reply:
		try:
			reply = reply.split("```")[1]
		except Exception as e:
			print(f"Error: {e}")

	return reply


def parse_html(html: str):

	# Parse the HTML with BeautifulSoup
	soup = BeautifulSoup(html, 'html.parser')
	
	# Remove unwanted elements (e.g., script, style, etc.)
	for unwanted in soup(['script', 'style', 'head', 'meta', 'noscript']):
		unwanted.decompose()
	
	# Extract the visible text
	visible_text = soup.get_text(separator='\n').strip()
	
	t = []
	for line in visible_text.splitlines():
		if line:
			t.append(line.strip())

	return "\n".join(t)


def text_to_markdown(text: str) -> str:

	messages = [
		{
			"role": "user",
			"content": "Please format the following text in markdown.\n\n" \
				"```\n" \
				f"{text}\n" \
				"```\n\n" \
				"Reply ONLY with the markdown, no commentary!"
		}
	]

	reply = chat(BASE_MODEL, messages) \
		.replace("\n", "\n\n")

	if "```" in reply:
		try:
			reply = reply.split("```")[1]
		except Exception as e:
			print(f"Error: {e}")
	
	if reply.startswith("markdown"):
		reply = reply.replace("markdown", "", 1)

	return reply.strip()


def pick_job_title(job_posting: str) -> str:

	messages = [
		{
			"role": "user",
			"content": "Please choose a title for this job posting.\n\n" \
				"```\n" \
				f"{job_posting}\n" \
				"```\n\n" \
				"Format the title as `<job title> at <company name>`.\n\n" \
				"Reply ONLY with the job title, no commentary!"
		}
	]

	reply = chat(BASE_MODEL, messages)

	reply = reply.split("\n")[0]

	return reply.strip()


def filter_non_alpha_numeric(text: str) -> str:

	import re

	return " ".join(re.sub('[^0-9a-zA-Z ]+', " ", text).split())


def sanitize_directory_name(text: str) -> str:

	text = text.replace("..", "")
	
	for character in ["/", "\\"]:
		text = text.replace(character, "")

	text = text.replace("..", "")

	text = text.strip()

	return text


def save(path, resume, job_posting, cover_letter, title="", save_id="") -> str:

	if not save_id:
		save_id = datetime.now().strftime("%Y%m%d%H%M%S")

	path = os.path.join(path, save_id)
	
	os.makedirs(path, exist_ok=True)

	resume_path = os.path.join(path, "resume.md")
	job_path = os.path.join(path, "job.md")
	letter_path = os.path.join(path, "letter.md")
	title_path = os.path.join(path, "title.md")

	for filename, data in [(resume_path, resume), (job_path, job_posting), (letter_path, cover_letter), (title_path, title if title else pick_job_title(job_posting))]:
		with open(filename, "w", encoding="utf-8") as file:
			file.write(data)

	return path


def load(path) -> tuple:

	paths = [
		os.path.join(path, "resume.md"),
		os.path.join(path, "job.md"),
		os.path.join(path, "letter.md")
	]

	data = []

	for path in paths:
		data.append(open(path, encoding="utf-8").read())

	return tuple(data)


def clear_message_logs(log_path="messages.md", debug=False):

	if debug:
		with open("messages.log", "w") as file:
			file.write("")
	with open(log_path, "w") as file:
		file.write("")


def log_messages(messages: list, title="", log_path="messages.md", debug=False):

	newlines = 3 * "\n"
	timestamp = datetime.now().strftime('%Y/%m/%d %H:%M:%S')

	# print(f"Writing to {os.path.abspath(log_path)}")

	# Writing to messages.log (Terminal-colored format)
	if debug:
		with open("messages.log", "a", encoding="utf-8") as file:
			file.write(f"\033[1mCONVERSATION AT {timestamp}\033[0m{newlines}")
			for message in messages:
				role = message["role"]
				content = re.sub(r'\n{3,}', '\n\n', message["content"]).strip()
				color = "\033[34m" if role == "user" else "\033[32m"
				file.write(f"{color}{role.upper()}\033[0m: {content}{newlines}")
			file.write(100 * "-" + newlines)

	# Writing to messages.md (Markdown formatted)
	with open(log_path, "a", encoding="utf-8") as file:
		file.write(f"# {timestamp} - {title}\n\n" if title else f"# {timestamp}\n\n")
		for message in messages:
			role = message["role"].capitalize()
			content = re.sub(r'\n{3,}', '\n\n', message["content"]).strip()
			file.write(f"## {role}\n\n{content}\n\n---\n\n")


def name_from_resume(resume: str) -> str:

	messages = [
		{
			"role": "user",
			"content": "Please get this person's first name using their resume.\n\n" \
				"```\n" \
				f"{resume}\n" \
				"```\n\n" \
				"Reply ONLY with their first name, no commentary!"
		}
	]

	reply = chat(BASE_MODEL, messages)

	if len(reply.split()) > 1:
		return ""

	name = reply \
		.lower() \
		.capitalize()

	return name


if __name__ == "__main__":
	main()