// Copyright 2026 Codemowers OÜ
// SPDX-License-Identifier: Apache-2.0

package tests

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os/exec"
	"reflect"
	"regexp"
	"strings"
	"testing"

	"github.com/google/cel-go/cel"
	"github.com/google/cel-go/common/types"
	"github.com/google/cel-go/common/types/ref"
	"github.com/google/cel-go/common/types/traits"
	"github.com/google/cel-go/ext"
	"go.yaml.in/yaml/v3"
)

// render templates the chart with a fixture from testdata.
func render(t *testing.T, fixture string, flags ...string) []byte {
	t.Helper()
	args := append([]string{"template", "kubeflow", "../chart", "--namespace", "kubeflow", "-f", "testdata/" + fixture + ".yaml"}, flags...)
	data, err := exec.Command("helm", args...).CombinedOutput()
	if err != nil {
		t.Fatalf("render: %v\n%s", err, data)
	}
	return data
}

// objects decodes rendered documents by kind/name.
func objects(t *testing.T, data []byte) map[string]map[string]any {
	t.Helper()
	result := map[string]map[string]any{}
	decoder := yaml.NewDecoder(bytes.NewReader(data))
	for {
		var obj map[string]any
		if err := decoder.Decode(&obj); err != nil {
			if err == io.EOF {
				return result
			}
			t.Fatal(err)
		}
		if obj["kind"] == nil {
			continue
		}
		result[obj["kind"].(string)+"/"+metadata(obj)["name"].(string)] = obj
	}
}

type expression struct{ Name, Expression, Message string }
type policy struct {
	Kind     string
	Metadata struct{ Name string }
	Spec     struct {
		Variables       []expression
		Validations     []expression
		MatchConditions []expression `yaml:"matchConditions"`
	}
}

func metadata(p map[string]any) map[string]any { return p["metadata"].(map[string]any) }

func get(obj map[string]any, path string) any {
	var v any = obj
	for _, key := range strings.Split(path, ".") {
		m, ok := v.(map[string]any)
		if !ok {
			return nil
		}
		v = m[key]
	}
	return v
}

func set(obj map[string]any, path string, value any) {
	parts := strings.Split(path, ".")
	m := obj
	for _, key := range parts[:len(parts)-1] {
		if _, ok := m[key].(map[string]any); !ok {
			m[key] = map[string]any{}
		}
		m = m[key].(map[string]any)
	}
	m[parts[len(parts)-1]] = value
}

// evaluator compiles admission CEL with the Kubernetes extensions it uses.
type evaluator struct {
	t        *testing.T
	env      *cel.Env
	programs map[string]cel.Program
}

func newEvaluator(t *testing.T) *evaluator {
	t.Helper()
	env, err := cel.NewEnv(
		cel.Variable("object", cel.DynType), cel.Variable("oldObject", cel.DynType),
		cel.Variable("request", cel.DynType), cel.Variable("variables", cel.DynType),
		cel.Variable("namespaceObject", cel.DynType),
		ext.TwoVarComprehensions(), ext.Lists(), ext.Strings(), cel.OptionalTypes(),
		// Kubernetes adds list.indexOf beyond the standard CEL extensions.
		cel.Function("indexOf", cel.MemberOverload("list_index_of", []*cel.Type{cel.ListType(cel.DynType), cel.DynType}, cel.IntType, cel.BinaryBinding(func(list, value ref.Val) ref.Val {
			l := list.(traits.Lister)
			for i := types.Int(0); i < l.Size().(types.Int); i++ {
				if l.Get(i).Equal(value) == types.True {
					return i
				}
			}
			return types.Int(-1)
		}))),
	)
	if err != nil {
		t.Fatal(err)
	}
	return &evaluator{t: t, env: env, programs: map[string]cel.Program{}}
}

var patchField = regexp.MustCompile(`\b(op|path|value):`)

func (e *evaluator) eval(expr string, activation map[string]any) any {
	e.t.Helper()
	expr = strings.ReplaceAll(expr, "JSONPatch{", "{")
	expr = patchField.ReplaceAllString(expr, `"$1":`)
	program, ok := e.programs[expr]
	if !ok {
		ast, issues := e.env.Compile(expr)
		if issues.Err() != nil {
			e.t.Fatalf("compile %s: %v", expr, issues.Err())
		}
		var err error
		if program, err = e.env.Program(ast); err != nil {
			e.t.Fatal(err)
		}
		e.programs[expr] = program
	}
	v, _, err := program.Eval(activation)
	if err != nil {
		e.t.Fatalf("evaluate %s: %v", expr, err)
	}
	native, err := v.ConvertToNative(reflect.TypeOf((*any)(nil)).Elem())
	if err != nil {
		e.t.Fatal(err)
	}
	// CEL map values convert through JSON for ordinary Go map/list values.
	data, err := json.Marshal(plain(native))
	if err != nil {
		e.t.Fatal(err)
	}
	var result any
	if err := json.Unmarshal(data, &result); err != nil {
		e.t.Fatal(err)
	}
	return result
}

func plain(value any) any {
	v := reflect.ValueOf(value)
	if !v.IsValid() {
		return nil
	}
	switch v.Kind() {
	case reflect.Map:
		result := map[string]any{}
		iter := v.MapRange()
		for iter.Next() {
			result[fmt.Sprint(iter.Key().Interface())] = plain(iter.Value().Interface())
		}
		return result
	case reflect.Slice:
		result := make([]any, v.Len())
		for i := range result {
			result[i] = plain(v.Index(i).Interface())
		}
		return result
	}
	return value
}

func matches(t *testing.T, e *evaluator, p policy, a map[string]any) bool {
	t.Helper()
	for _, c := range p.Spec.MatchConditions {
		if e.eval(c.Expression, a) != true {
			return false
		}
	}
	return true
}
