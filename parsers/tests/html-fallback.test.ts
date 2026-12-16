/** @jest-environment-options {"customExportConditions":["node","node-addons"]} */

import { AlexandrasKitchenParser } from "../sites/alexandras-kitchen";
import { AllRecipesParser } from "../sites/allrecipes";
import { DamnDeliciousParser } from "../sites/damn-delicious";
import { EpicuriousParser } from "../sites/epicurious";
import { FoodAndWineParser } from "../sites/food-and-wine";
import { FoodNetworkParser } from "../sites/food-network";
import { LauraInTheKitchenParser } from "../sites/laurainthekitchen.com";
import { SeriousEatsParser } from "../sites/serious-eats";
import { SmittenKitchenParser } from "../sites/smitten-kitchen";

jest.mock("cheerio", () => jest.requireActual("cheerio/slim"));

const title = "Roasted Carrots";
const ingredient = "4 large carrots";
const instruction = "Roast until the carrots are tender.";
const imageUrl = "https://example.com/roasted-carrots.jpg";

describe("HTML-only recipe pages", () => {
  it.each([
    ["Alexandra's Kitchen", new AlexandrasKitchenParser(), "https://alexandracooks.com/recipe"],
    ["Allrecipes", new AllRecipesParser(), "https://www.allrecipes.com/recipe"],
    ["Epicurious", new EpicuriousParser(), "https://www.epicurious.com/recipe"],
    ["Food & Wine", new FoodAndWineParser(), "https://www.foodandwine.com/recipe"],
    ["Serious Eats", new SeriousEatsParser(), "https://www.seriouseats.com/recipe"],
  ] as const)("%s reads a standard recipe card", async (_, parser, source) => {
    const recipe = await parser.parse(`
      <meta property="og:image" content="${imageUrl}">
      <h1>${title}</h1>
      <ul class="recipe-ingredients"><li>${ingredient}</li></ul>
      <ol class="recipe-instructions"><li>${instruction}</li></ol>
    `, source);

    expect(recipe).toMatchObject({
      title,
      source,
      imageUrl,
      ingredients: [{ text: ingredient }],
      instructions: [{ stepNumber: 1, text: instruction }],
    });
  });

  it("reads Smitten Kitchen Jetpack recipe sections", async () => {
    const source = "https://smittenkitchen.com/recipe";
    const recipe = await new SmittenKitchenParser().parse(`
      <h1 class="jetpack-recipe-title">${title}</h1>
      <p class="jetpack-recipe-source">Source: Deb Perelman</p>
      <div class="jetpack-recipe-ingredients">
        <h5>Vegetables</h5>
        <ul><li class="jetpack-recipe-ingredient">${ingredient}</li></ul>
      </div>
      <div class="jetpack-recipe-directions"><p>${instruction}</p></div>
      <div class="post-thumbnail-container"><img src="${imageUrl}"></div>
      <p class="jetpack-recipe-prep-time">Prep: 10 minutes</p>
      <p class="jetpack-recipe-cook-time">Cook: 25 minutes</p>
      <p class="jetpack-recipe-time">Time: 35 minutes</p>
      <p class="jetpack-recipe-servings">Servings: 4</p>
    `, source);

    expect(recipe).toMatchObject({
      title,
      source,
      author: "Deb Perelman",
      imageUrl,
      ingredients: [{ text: "## Vegetables" }, { text: ingredient }],
      instructions: [{ stepNumber: 1, text: instruction }],
      prepTime: "10 minutes",
      cookTime: "25 minutes",
      totalTime: "35 minutes",
      servings: "4",
    });
  });

  it("reads Damn Delicious directions and ingredients from labeled lists", async () => {
    const source = "https://damndelicious.net/recipe";
    const recipe = await new DamnDeliciousParser().parse(`
      <h1 class="entry-title">${title}</h1>
      <h3>Ingredients</h3><ul><li>${ingredient}</li></ul>
      <h3>Directions</h3><ol><li>${instruction}</li></ol>
    `, source);

    expect(recipe).toMatchObject({
      title,
      source,
      ingredients: [{ text: ingredient }],
      instructions: [{ stepNumber: 1, text: instruction }],
    });
  });

  it("reads Food Network ingredient labels and numbered steps", async () => {
    const source = "https://www.foodnetwork.com/recipes/roasted-carrots";
    const recipe = await new FoodNetworkParser().parse(`
      <h1 class="o-AssetTitle__a-HeadlineText">${title}</h1>
      <div class="o-Ingredients__a-Ingredient"><span class="o-Ingredients__a-Ingredient--CheckboxLabel">${ingredient}</span></div>
      <div class="o-Ingredients__a-Ingredient">Deselect all</div>
      <div class="o-Method__m-Step">${instruction}</div>
      <meta property="og:image" content="${imageUrl}">
    `, source);

    expect(recipe).toMatchObject({
      title,
      source,
      imageUrl,
      ingredients: [{ text: ingredient }],
      instructions: [{ stepNumber: 1, text: instruction }],
    });
  });

  it("combines Laura in the Kitchen preparation and cooking times", async () => {
    const source = "https://www.laurainthekitchen.com/recipes/roasted-carrots";
    const recipe = await new LauraInTheKitchenParser().parse(`
      <div class="cs-page-title"><h1>${title}</h1></div>
      <div class="cs-recipe-details">
        <div><span>Preparation</span> 10 minutes</div>
        <div><span>Cook</span> 1 hour 25 minutes</div>
        <div><span>Servings</span> 4</div>
      </div>
      <ul class="cs-ingredients-check-list"><li>${ingredient}</li></ul>
      <div class="cs-recipe-single-preparation"><ul><li>1) ${instruction}</li></ul></div>
    `, source);

    expect(recipe).toMatchObject({
      title,
      source,
      ingredients: [{ text: ingredient }],
      instructions: [{ stepNumber: 1, text: instruction }],
      prepTime: "PT10M",
      cookTime: "PT1H25M",
      totalTime: "PT1H35M",
      servings: "4",
    });
  });
});
