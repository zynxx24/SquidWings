//! Port of skills/selection.py and skills/design.py: which skills a request gets.
//!
//! A `Book` holds every loaded skill in load order with the trigger weights over the routable ones.
//! It wakes contextual skills, picks the guides for a prompt (with the built-in companions and one
//! rotating design partner), lists what the model is told about, and writes the prompt's index.

use super::skill::Skill;
use crate::relevance::{TriggerWeights, has_phrase};
use std::collections::{HashMap, HashSet};

pub const DESIGN_POOL: &str = "design";

pub struct Book {
    skills: Vec<Skill>,
    by_name: HashMap<String, usize>,
    weights: TriggerWeights,
}

/// Python's `items[:limit]` length.
fn head(len: usize, limit: i64) -> usize {
    if limit >= 0 { (limit as usize).min(len) } else { len.saturating_sub(limit.unsigned_abs() as usize) }
}

fn lower(text: &str) -> String {
    text.to_lowercase()
}

impl Book {
    /// `skills` in load order, names unique (a dict's values).
    pub fn new(skills: Vec<Skill>) -> Self {
        let weights = TriggerWeights::new(
            skills.iter().filter(|s| s.scope != "always").map(|s| (s.name.clone(), s.triggers.clone())).collect(),
        );
        let by_name = skills.iter().enumerate().map(|(i, s)| (s.name.clone(), i)).collect();
        Book { skills, by_name, weights }
    }

    pub fn skills(&self) -> &[Skill] {
        &self.skills
    }

    pub fn get(&self, name: &str) -> Option<usize> {
        self.by_name.get(name).copied()
    }

    /// How many of `words` appear in `text` as whole phrases.
    pub fn hits(words: &[String], text: &str) -> usize {
        words.iter().filter(|w| has_phrase(w, text)).count()
    }

    /// How strongly a lowercased request calls for the skill; 0 when no trigger matches.
    pub fn score(&self, skill: &Skill, text: &str) -> f64 {
        if skill.triggers.is_empty() {
            return 0.0;
        }
        if !self.weights.contains(&skill.name) {
            return Self::hits(&skill.triggers, text) as f64;
        }
        self.weights.score(&skill.name, text)
    }

    /// The skill is for other kinds of task.
    fn other_task(skill: &Skill, task: &str) -> bool {
        !task.is_empty() && !skill.tasks.is_empty() && !skill.tasks.iter().any(|t| t == task)
    }

    /// Contextual skills this request wakes; one limited to other tasks stays asleep.
    pub fn woken(&self, user_input: &str, task: &str) -> Vec<usize> {
        let text = lower(user_input);
        (0..self.skills.len())
            .filter(|&i| {
                let s = &self.skills[i];
                s.scope == "contextual"
                    && self.score(s, &text) != 0.0
                    && (s.context.is_empty() || Self::hits(&s.context, &text) > 0)
                    && !Self::other_task(s, task)
            })
            .collect()
    }

    /// Built-in skills that come with this work: a picked skill they accompany, or their own trigger.
    pub fn companions(&self, text: &str, picked: &[String]) -> Vec<usize> {
        let lowered = lower(text);
        (0..self.skills.len())
            .filter(|&i| {
                let s = &self.skills[i];
                !s.companion.is_empty()
                    && (s.companion.iter().any(|c| picked.contains(c)) || self.score(s, &lowered) != 0.0)
            })
            .collect()
    }

    /// Skills of a rotation pool meant for this task.
    pub fn pool_members(&self, pool: &str, task: &str) -> Vec<usize> {
        (0..self.skills.len())
            .filter(|&i| self.skills[i].pool == pool && !Self::other_task(&self.skills[i], task))
            .collect()
    }

    fn design_work(&self, text: &str, task: &str) -> bool {
        self.skills.iter().any(|s| {
            (s.pool == DESIGN_POOL || s.wants.iter().any(|w| w == DESIGN_POOL))
                && self.score(s, text) != 0.0
                && !Self::other_task(s, task)
        })
    }

    /// The design guide this request gets, or None when it is not design work. A named one wins, then
    /// one awake in the chat, then the one used longest ago (`history`, oldest first, read only when
    /// needed).
    pub fn design_partner(
        &self,
        user_input: &str,
        task: &str,
        active: &HashSet<String>,
        history: impl FnOnce() -> Vec<String>,
    ) -> Option<usize> {
        let text = lower(user_input);
        let members = self.pool_members(DESIGN_POOL, task);
        if members.is_empty() || !self.design_work(&text, task) {
            return None;
        }
        let mut best: Option<(usize, f64)> = None;
        for &i in &members {
            let m = &self.skills[i];
            let score = self.score(m, &text);
            if m.scope == "contextual"
                && score != 0.0
                && (m.context.is_empty() || Self::hits(&m.context, &text) > 0)
                && best.is_none_or(|(_, b)| score > b)
            {
                best = Some((i, score));
            }
        }
        if let Some((i, _)) = best {
            return Some(i);
        }
        if let Some(&i) = members.iter().find(|&&i| active.contains(&self.skills[i].name)) {
            return Some(i);
        }
        let history = history();
        let order: HashMap<&str, i64> = history.iter().enumerate().map(|(n, name)| (name.as_str(), n as i64)).collect();
        members
            .iter()
            .enumerate()
            .min_by_key(|&(pos, &i)| (order.get(self.skills[i].name.as_str()).copied().unwrap_or(-1), pos))
            .map(|(_, &i)| i)
    }

    /// `lead` conducts `other`: names it in `leads`, or leads a guide that does (any depth).
    pub fn conducts(&self, lead: usize, other: usize) -> bool {
        let target = &self.skills[other].name;
        let mut seen: HashSet<usize> = HashSet::from([lead]);
        let mut queue = vec![lead];
        while let Some(i) = queue.pop() {
            for name in &self.skills[i].leads {
                if name == target {
                    return true;
                }
                if let Some(next) = self.get(name)
                    && seen.insert(next)
                {
                    queue.push(next);
                }
            }
        }
        false
    }

    /// `lead` has work to lead here: it conducts another picked guide, or no other guide (outside the UI
    /// design pool) was picked. Colour asked for inside a web job conducts nothing there, so it does not lead.
    fn heads(&self, lead: usize, chosen: &[usize]) -> bool {
        let mut others = chosen.iter().copied().filter(|&o| o != lead && self.skills[o].pool != DESIGN_POOL).peekable();
        others.peek().is_none() || others.any(|o| self.conducts(lead, o))
    }

    /// The guide that leads this request. Only a guide with `leads` that is the most relevant one, or
    /// conducts it, may lead ("landing page warna hangat" stays a web job); of those, the one no other
    /// conducts (the director over the colour and 3D guides it calls in).
    pub fn lead(&self, chosen: &[usize]) -> Option<usize> {
        // Members of the UI design pool are never the main guide: the rotation swaps them for a partner.
        let first = *chosen.iter().find(|&&i| self.skills[i].pool != DESIGN_POOL)?;
        let leaders: Vec<usize> = chosen
            .iter()
            .copied()
            .filter(|&i| {
                !self.skills[i].leads.is_empty() && (i == first || self.conducts(i, first)) && self.heads(i, chosen)
            })
            .collect();
        leaders
            .iter()
            .copied()
            .find(|&i| !leaders.iter().any(|&o| o != i && self.conducts(o, i) && !self.conducts(i, o)))
    }

    /// The guides for a prompt, most relevant first, then their companions.
    pub fn select(
        &self,
        user_input: &str,
        limit: i64,
        active: &[String],
        task: &str,
        history: impl FnOnce() -> Vec<String>,
    ) -> Vec<usize> {
        let text = lower(user_input);
        let now: HashSet<String> =
            self.woken(user_input, task).into_iter().map(|i| self.skills[i].name.clone()).collect();
        let awake: HashSet<String> = active.iter().cloned().chain(now.iter().cloned()).collect();
        let mut scored: Vec<(f64, usize)> = Vec::new();
        for (i, s) in self.skills.iter().enumerate() {
            if s.scope == "always" || (s.scope == "contextual" && !awake.contains(&s.name)) || Self::other_task(s, task)
            {
                continue;
            }
            let mut score = self.score(s, &text);
            if score != 0.0 {
                if now.contains(&s.name) {
                    score *= 2.0;
                }
                scored.push((score, i));
            }
        }
        // Python's sort(reverse=True) is stable: equal scores keep load order.
        scored.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
        let mut chosen: Vec<usize> =
            scored.into_iter().map(|(_, i)| i).filter(|&i| self.skills[i].companion.is_empty()).collect();
        // A guide for just talking steps aside when the request also asks for work ("pusing, error npm").
        if chosen.iter().any(|&i| !self.skills[i].solo) {
            chosen.retain(|&i| !self.skills[i].solo);
        }
        let mut picked: Vec<usize> = if let Some(lead) = self.lead(&chosen) {
            // The lead owns the work and its look, so the rotating UI design partner stays out; the
            // guides it conducts come before unrelated ones.
            let mut rest: Vec<usize> = chosen
                .iter()
                .copied()
                .filter(|&i| i != lead && (self.skills[i].pool != DESIGN_POOL || self.conducts(lead, i)))
                .collect();
            rest.sort_by_key(|&i| !self.conducts(lead, i));
            rest.truncate(head(rest.len(), limit));
            std::iter::once(lead).chain(rest).collect()
        } else {
            match self.design_partner(user_input, task, &awake, history) {
                Some(partner) => {
                    let mut rest: Vec<usize> =
                        chosen.into_iter().filter(|&i| self.skills[i].pool != DESIGN_POOL).collect();
                    rest.truncate(head(rest.len(), limit));
                    rest.push(partner);
                    rest
                }
                None => {
                    let n = head(chosen.len(), limit);
                    chosen[..n].to_vec()
                }
            }
        };
        let names: Vec<String> = picked.iter().map(|&i| self.skills[i].name.clone()).collect();
        picked.extend(self.companions(&text, &names));
        picked
    }

    /// Tools the awake contextual skills need.
    pub fn tools_for(&self, active: &[String]) -> Vec<String> {
        active.iter().filter_map(|name| self.get(name)).flat_map(|i| self.skills[i].tools.iter().cloned()).collect()
    }

    /// Skills the model is told about: core ones for this task, plus contextual ones awake in the chat.
    pub fn visible(&self, active: &[String], task: &str) -> Vec<usize> {
        (0..self.skills.len())
            .filter(|&i| {
                let s = &self.skills[i];
                let awake = active.contains(&s.name);
                s.scope != "always" && (awake || (s.scope != "contextual" && !Self::other_task(s, task)))
            })
            .collect()
    }

    /// One line per skill so the model knows what it can ask for. With `limit` (0 = all) or a query,
    /// the ones awake in the chat come first, then those the query calls for, then the best `ranked`.
    pub fn index_text(
        &self,
        active: &[String],
        task: &str,
        query: &str,
        ranked: &HashMap<String, f64>,
        limit: usize,
        stored: usize,
    ) -> String {
        let mut shown = self.visible(active, task);
        if shown.is_empty() {
            return String::new();
        }
        let mut hidden = 0;
        if !query.is_empty() || (limit > 0 && shown.len() > limit) {
            let text = lower(query);
            // Each key once per skill, as Python's sorted(key=...) does; scoring inside the comparison
            // ran the trigger scan n log n times.
            let mut keyed: Vec<(u8, f64, f64, usize)> = shown
                .iter()
                .map(|&i| {
                    let s = &self.skills[i];
                    let own = if text.is_empty() { 0.0 } else { -self.score(s, &text) };
                    let first = if active.contains(&s.name) { 0 } else { 1 };
                    (first, own, -ranked.get(&s.name).copied().unwrap_or(0.0), i)
                })
                .collect();
            keyed.sort_by(|a, b| {
                a.0.cmp(&b.0)
                    .then(a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal))
                    .then(a.2.partial_cmp(&b.2).unwrap_or(std::cmp::Ordering::Equal))
                    .then_with(|| self.skills[a.3].name.cmp(&self.skills[b.3].name))
            });
            shown = keyed.into_iter().map(|k| k.3).collect();
            let keep = if limit > 0 { limit.min(shown.len()) } else { shown.len() };
            hidden = shown.len() - keep;
            shown.truncate(keep);
        }
        let mut out = String::from("[SKILLS: call load_skill(name) for the full guide]");
        if hidden > 0 {
            out.push_str(&format!(
                "\n({hidden} more skills fit less well and are not listed: load_skill(search=\"what you need\") finds them.)"
            ));
        }
        if stored > 0 {
            out.push_str(&format!(
                "\n(Plus {stored} stored skills not listed here: load_skill(search=\"what you need\") finds them.)"
            ));
        }
        for i in shown {
            let s = &self.skills[i];
            let missing = s.missing();
            let note =
                if missing.is_empty() { String::new() } else { format!(" (belum terpasang: {})", missing.join(", ")) };
            out.push_str(&format!("\n- {}: {}{}", s.name, s.description, note));
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn skill(name: &str, triggers: &[&str], scope: &str) -> Skill {
        Skill {
            name: name.into(),
            description: format!("{name} guide"),
            triggers: triggers.iter().map(|t| t.to_string()).collect(),
            scope: scope.into(),
            ..Skill::default()
        }
    }

    #[test]
    fn selects_wakes_and_rotates() {
        let mut aislop = skill("aislop", &["landing page"], "core");
        aislop.companion = vec!["build-web".into()];
        let mut ui = skill("design-ui", &["desain", "ui"], "core");
        ui.pool = DESIGN_POOL.into();
        let mut imp = skill("impeccable", &["impeccable"], "contextual");
        imp.pool = DESIGN_POOL.into();
        let book = Book::new(vec![
            skill("build-web", &["landing page", "website"], "core"),
            ui,
            imp,
            aislop,
            skill("rules", &["apa saja"], "always"),
        ]);
        let names = |v: Vec<usize>| v.into_iter().map(|i| book.skills()[i].name.clone()).collect::<Vec<_>>();
        assert_eq!(names(book.woken("pakai Impeccable", "")), ["impeccable"]);
        let pick = book.select("Buat landing page desain", 2, &[], "", || vec!["design-ui".into()]);
        assert_eq!(names(pick), ["build-web", "impeccable", "aislop"]);
        assert_eq!(names(book.visible(&[], "")), ["build-web", "design-ui", "aislop"]);
        assert!(book.index_text(&[], "", "", &HashMap::new(), 0, 3).contains("(Plus 3 stored skills"));
        assert_eq!(head(5, -2), 3);
    }

    #[test]
    fn a_lead_comes_first_and_keeps_the_ui_partner_out() {
        let mut director = skill("sutradara", &["video"], "core");
        director.leads = vec!["warna".into(), "studio".into()];
        let mut colour = skill("warna", &["warna", "grading"], "core");
        colour.leads = vec!["studio".into()];
        let mut ui = skill("design-ui", &["warna", "logo"], "core");
        ui.pool = DESIGN_POOL.into();
        let mut friend = skill("teman-curhat", &["pusing", "sedih"], "core");
        friend.solo = true;
        let book = Book::new(vec![
            ui,
            colour,
            skill("studio", &["studio", "grading"], "core"),
            director,
            skill("web-research", &["cari"], "core"),
            skill("fix-bug", &["error"], "core"),
            friend,
            skill("build-web", &["landing page"], "core"),
        ]);
        let names = |v: Vec<usize>| v.into_iter().map(|i| book.skills()[i].name.clone()).collect::<Vec<_>>();
        let none = Vec::new;
        // The director leads its colour guide; the UI design guide stays out of a video.
        assert_eq!(names(book.select("video logo grading warna", 2, &[], "", none)), ["sutradara", "warna", "studio"]);
        // Colour alone leads when no director is called; unrelated guides come after the ones it leads.
        assert_eq!(names(book.select("cari grading warna di studio", 1, &[], "", none)), ["warna", "studio"]);
        // Colour that is not the main ask does not lead a web job.
        let (web, colour_at) = (book.get("build-web").unwrap(), book.get("warna").unwrap());
        assert_eq!(book.lead(&[web, colour_at]), None);
        assert_eq!(book.lead(&[colour_at, web]), None);
        assert_eq!(book.lead(&[colour_at]), Some(colour_at));
        // Without a lead the old rotation is unchanged.
        assert_eq!(names(book.select("logo", 2, &[], "", none)), ["design-ui"]);
        // The friend steps aside for work, and stays when the person only wants to talk.
        assert_eq!(names(book.select("pusing, error terus", 2, &[], "", none)), ["fix-bug"]);
        assert_eq!(names(book.select("aku sedih", 2, &[], "", none)), ["teman-curhat"]);
        let (director, colour, studio) =
            (book.get("sutradara").unwrap(), book.get("warna").unwrap(), book.get("studio").unwrap());
        assert!(book.conducts(director, studio) && book.conducts(colour, studio) && !book.conducts(colour, director));
    }
}
