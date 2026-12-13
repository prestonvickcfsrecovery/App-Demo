# Neuro onboarding

Miguel and Preston edit this folder for the Thriver Companion onboarding demo.

| To change | Edit |
| --- | --- |
| Neuro’s words and the lesson text | [copy.js](copy.js) |
| Screen order | [sequence.js](sequence.js) |
| Assessment questions and choices | [questions.js](questions.js) |
| Phone layout, colors and spacing | [styles.css](styles.css) |
| Neuro’s poses | [Artwork](assets/neuro/) and [pose selection](neuro.js) |
| Screen behavior | [onboarding.js](onboarding.js) |
| Assessment saving, validation and database layout | [Assessment backend](backend/) |
| Member quotes | [member-stories.js](member-stories.js) |

Open a file on GitHub, select the pencil, make your edit, and choose **Commit changes**. Screen changes saved to the main branch publish through Preston’s existing App-Demo deployment. Refresh the file before starting another edit so you see your teammate’s latest version.

[Try the demo](https://thriver-companion-demo.vercel.app/) or [jump to a screen](https://thriver-companion-demo.vercel.app/review.html). Use made-up answers.

For a local preview, run `python3 -m http.server 8000 --bind 127.0.0.1 --directory onboarding` from the repository root and open http://127.0.0.1:8000/.

To run the same screens with assessment saving enabled, follow the [backend setup](backend/README.md).
