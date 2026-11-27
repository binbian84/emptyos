"""Browser regressions for Learn's navigation, rendering and failed writes."""
import pytest

pytestmark = pytest.mark.interactive


def test_lesson_renderer_escapes_html_and_preserves_citations(app_page):
    page = app_page("learn")
    result = page.evaluate("""() => {
      const root=document.createElement('div');
      root.innerHTML=renderLessonBody('<img src="missing" onerror="void(0)">\\n<button class="eos-pdf-anchor" data-pdf-path="demo.pdf" data-pdf-page="1" data-pdf-title="Demo">PDF p.1</button>');
      return [root.querySelectorAll('[onerror],script').length, root.querySelectorAll('button.eos-pdf-anchor').length];
    }""")
    assert result == [0, 1]
    assert "Python comment" in page.evaluate("renderLessonBody('    # Python comment')")
    assert "Repeated title" not in page.evaluate("renderLessonBody('# Repeated title\\n\\n## Content\\nText')")


@pytest.mark.parametrize("embed", ["![[a/b.png|Caption]]", "![[a/b.png]]", "![[a/b.png|200]]"])
def test_lesson_images_use_one_vault_url(app_page, embed):
    page = app_page("learn")
    src = page.evaluate("""md => {
      const root=document.createElement('div'); root.innerHTML=renderLessonBody(md);
      return root.querySelector('img').getAttribute('src');
    }""", embed)
    assert src == "/api/vault/file?path=a%2Fb.png"


def test_quiz_switch_drops_answers_and_ignores_late_response(app_page):
    page = app_page("learn")
    result = page.evaluate("""async () => {
      const requests=[], rendered=[];
      window.fetch=()=>new Promise(resolve=>requests.push(data=>resolve({json:()=>Promise.resolve(data)})));
      renderQuiz=(id,idx,res)=>rendered.push(res.title);
      QUIZ_ANSWERS={0:'A'};
      const a=showQuiz('a',0), b=showQuiz('b',0);
      const cleared=Object.keys(QUIZ_ANSWERS).length===0;
      requests[1]({title:'B',questions:[]}); await b;
      requests[0]({title:'A',questions:[]}); await a;
      return {cleared,rendered};
    }""")
    assert result == {"cleared": True, "rendered": ["B"]}


def test_failed_completion_stays_on_lesson(app_page):
    page = app_page("learn")
    result = page.evaluate("""async () => {
      const messages=[]; EOS_UI.toast=(msg)=>messages.push(msg);
      EOS.apiSafe=async()=>({error:'disk full'});
      STATE.lesson={course_id:'c1',index:0,next:1};
      const before=location.hash; await markCompleteAndNext();
      return {same:location.hash===before,messages};
    }""")
    assert result == {"same": True, "messages": ["disk full"]}


def test_failed_review_is_not_counted(app_page):
    page = app_page("learn")
    result = page.evaluate("""async () => {
      STATE.review={queue:[{id:'a'}],idx:0,done:0,quiz:{questions:[{answer:'A'}]}};
      REVIEW_ANSWERS={0:'A'};
      window.fetch=async()=>({json:async()=>({error:'disk full'})});
      EOS_UI.toast=()=>{}; renderReviewCard=()=>{throw Error('must not show saved');};
      await submitReview(); return STATE.review.done;
    }""")
    assert result == 0
